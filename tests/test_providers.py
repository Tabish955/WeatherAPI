"""Adapter contract tests, run entirely against fixtures.

These are the tests that would have caught (and will catch) a publisher changing a
field name. Each adapter must: return canonical units, produce a usable condition, and
never raise on a partially understood payload.
"""

from __future__ import annotations

import pytest

from weatherapi.core.aggregate import WANT_ALL
from weatherapi.core.codes import Condition
from weatherapi.core.http import HttpClient
from weatherapi.providers import registry
from weatherapi.providers.base import Section


@pytest.fixture()
async def client(settings):
    http = HttpClient(settings, None)   # no cache: always replay the fixture
    yield http
    await http.aclose()


def provider(provider_id: str, client, settings):
    return registry.BY_ID[provider_id](client, settings)


@pytest.mark.parametrize("provider_id", [
    "open_meteo", "met_no", "weather_com", "bbc", "metoffice", "msn", "accuweather",
])
async def test_every_adapter_returns_usable_data(provider_id, client, settings, london):
    instance = provider(provider_id, client, settings)
    ok, reason = instance.available()
    assert ok, reason
    payload = await instance.fetch(london, set(WANT_ALL), hours=12, days=5)
    assert payload.has_anything(), f"{provider_id} returned nothing"
    if payload.current:
        assert payload.current.temp_c is not None
        assert -80 < payload.current.temp_c < 60, "temperature must be in Celsius"
    for hour in payload.hourly:
        assert hour.time is not None
        assert hour.temp_c is None or -80 < hour.temp_c < 60
        assert hour.wind_kph is None or 0 <= hour.wind_kph < 400
        assert hour.humidity_pct is None or 0 <= hour.humidity_pct <= 100
    for day in payload.daily:
        assert day.temp_max_c is None or -80 < day.temp_max_c < 60
        if day.temp_max_c is not None and day.temp_min_c is not None:
            assert day.temp_min_c <= day.temp_max_c
    for hour in payload.hourly:
        assert hour.condition is None or isinstance(hour.condition.code, Condition)


async def test_open_meteo_maps_wmo_and_keeps_raw_code(client, settings, london):
    payload = await provider("open_meteo", client, settings).fetch(
        london, {Section.CURRENT, Section.HOURLY}, hours=6, days=2)
    assert payload.current.condition.raw_system == "wmo"
    assert payload.current.condition.raw == 3
    assert payload.current.condition.code is Condition.OVERCAST
    assert len(payload.hourly) == 6
    # Precipitation probability must survive as a percentage, not a fraction.
    assert all(0 <= (h.precip_prob_pct or 0) <= 100 for h in payload.hourly)


async def test_open_meteo_air_quality_and_geocode(client, settings, london):
    instance = provider("open_meteo", client, settings)
    payload = await instance.fetch(london, {Section.AIR}, hours=1, days=1)
    assert payload.air_quality.aqi_us == 34.0
    assert payload.air_quality.aqi_category == "good"
    results = await instance.geocode("London", limit=3)
    assert results and results[0].country_code == "GB"
    assert results[0].timezone == "Europe/London"


async def test_met_no_converts_ms_to_kmh(client, settings, london):
    import json

    from weatherapi.core.config import FIXTURE_DIR

    raw = json.loads((FIXTURE_DIR / "met_no" / "forecast.json").read_text())
    series = [row["data"]["instant"]["details"]["wind_speed"]
              for row in raw["properties"]["timeseries"]]

    payload = await provider("met_no", client, settings).fetch(
        london, {Section.CURRENT}, hours=1, days=1)
    # MET Norway serves m/s and the adapter must emit km/h. The adapter picks the hour
    # nearest "now", so identify which series value it used: dividing the output by 3.6
    # must land on one of them. If the conversion were ever dropped, the output would
    # equal a series value directly and this comparison would fail.
    implied_ms = payload.current.wind_kph / 3.6
    assert min(abs(implied_ms - value) for value in series) < 0.02
    assert payload.current.wind_kph > 3
    assert payload.current.pressure_hpa > 900


async def test_met_no_symbol_mapping(client, settings, london):
    from weatherapi.providers.met_no import symbol_to_condition

    assert symbol_to_condition("clearsky_day") is Condition.CLEAR
    assert symbol_to_condition("partlycloudy_night") is Condition.PARTLY_CLOUDY
    assert symbol_to_condition("heavyrainandthunder") is Condition.SEVERE_THUNDERSTORM
    assert symbol_to_condition("nonsense") is Condition.UNKNOWN


async def test_weather_com_columns_stay_aligned(client, settings, london):
    import json

    from weatherapi.core.config import FIXTURE_DIR

    raw = json.loads((FIXTURE_DIR / "weather_com" / "hourly.json").read_text())
    payload = await provider("weather_com", client, settings).fetch(
        london, {Section.HOURLY}, hours=8, days=2)
    assert len(payload.hourly) == 8
    # The first surviving hour must carry the first column of every parallel array.
    first = payload.hourly[0]
    index = raw["temperature"].index(first.temp_c) if first.temp_c in raw["temperature"] else None
    assert index is not None
    assert first.precip_prob_pct == raw["precipChance"][index]
    assert first.wind_kph == raw["windSpeed"][index]


async def test_bbc_folds_day_and_night_reports(client, settings, london):
    payload = await provider("bbc", client, settings).fetch(
        london, {Section.DAILY, Section.CURRENT}, hours=6, days=4)
    assert payload.current.station == "London Heathrow"
    assert payload.current.visibility_km == 15.0          # "GO" code
    assert len(payload.daily) >= 3
    for day in payload.daily:
        assert day.temp_min_c <= day.temp_max_c
        assert day.precip_prob_pct is None or 0 <= day.precip_prob_pct <= 100


async def test_metoffice_decodes_single_letter_fields(client, settings, london):
    payload = await provider("metoffice", client, settings).fetch(
        london, set(WANT_ALL), hours=8, days=3)
    assert payload.current.temp_c is not None
    assert payload.current.wind_kph == pytest.approx(14.48, abs=0.2)   # 9 mph
    assert payload.hourly and len(payload.hourly) > 0
    assert payload.daily and len(payload.daily) >= 2
    assert payload.current.condition.raw_system == "metoffice"


async def test_msn_tolerant_parser_survives_wrapper(client, settings, london):
    payload = await provider("msn", client, settings).fetch(
        london, set(WANT_ALL), hours=10, days=4)
    assert payload.current.temp_c == 12.0
    assert payload.current.humidity_pct == 77
    assert len(payload.hourly) == 10
    assert len(payload.daily) == 4
    assert payload.astro and payload.astro[0].sunrise is not None


async def test_accuweather_parses_embedded_page_state(client, settings, london):
    payload = await provider("accuweather", client, settings).fetch(
        london, {Section.CURRENT, Section.DAILY}, hours=6, days=3)
    assert payload.current is not None
    assert payload.current.temp_c == 11.0
    assert len(payload.daily) == 3
    assert payload.daily[0].condition.raw_system == "accuweather"


async def test_nws_refuses_outside_the_united_states(client, settings, london):
    from weatherapi.core.http import Unsupported

    with pytest.raises(Unsupported):
        await provider("nws", client, settings).fetch(london, set(WANT_ALL), hours=4, days=2)


async def test_nws_parses_a_us_point(client, settings):
    from weatherapi.core.models import GeoPoint

    nyc = GeoPoint(name="New York", admin1="NY", country="United States",
                   country_code="US", lat=40.7128, lon=-74.006, timezone="America/New_York")
    payload = await provider("nws", client, settings).fetch(
        nyc, set(WANT_ALL), hours=60, days=3)
    assert payload.current.temp_c is not None
    assert -20 < payload.current.temp_c < 40            # F -> C conversion happened
    assert payload.alerts and payload.alerts[0].severity == "moderate"
    assert len(payload.daily) == 3


async def test_retired_provider_reports_itself_unavailable(client, settings):
    yahoo = provider("yahoo", client, settings)
    ok, reason = yahoo.available()
    assert ok is False
    assert "retired" in (reason or "")


async def test_timeanddate_html_extraction_is_opt_in(client, settings, london):
    payload = await provider("timeanddate", client, settings).fetch(
        london, {Section.ASTRO}, hours=1, days=1)
    assert payload.astro
    assert payload.astro[0].computed is False
    assert payload.astro[0].sunrise.hour == 4           # 4:43 AM in the fixture
    assert payload.astro[0].day_length_seconds == 16 * 3600 + 38 * 60


def test_catalogue_is_self_consistent():
    catalogue = registry.meta_catalogue()
    assert len(catalogue) == len(registry.CLASSES)
    for row in catalogue:
        assert row["id"] and row["name"] and row["site"] and row["attribution"]
        assert row["evidence"] in {"observed", "derived", "inferred"}
        assert row["status"] in {"stable", "experimental", "degraded"}
        assert 0 < row["weight"] <= 1
        assert row["capabilities"], "every provider must claim at least one section"
    sections = set(registry.supports(Section.DAILY))
    assert {"open_meteo", "weather_com", "bbc", "metoffice", "msn"} <= sections
