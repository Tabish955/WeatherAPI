"""Open-Meteo, verified against responses the service actually sent.

Every payload under ``fixtures/captured/`` is a real body captured from the public
endpoints on 2026-12-23 (see ``fixtures/captured/MANIFEST.md``). These tests run the
production parser over those bytes and assert the numbers the service reported, so a
regression shows up as a wrong temperature rather than a schema mismatch.

No sockets are opened: the same bodies are fed back through the transport the adapter
would normally use.
"""

from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from weatherapi.core.astro import compute_astro
from weatherapi.core.codes import Condition, from_wmo
from weatherapi.core.config import get_settings
from weatherapi.core.mirror import MirrorClient
from weatherapi.core.models import GeoPoint
from weatherapi.providers.open_meteo import OpenMeteo

CAPTURED = Path(__file__).resolve().parents[1] / "fixtures" / "captured"


def payload(name: str) -> dict:
    return json.loads((CAPTURED / name).read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def forecast() -> dict:
    return payload("open_meteo_forecast_hyderabad.json")


@pytest.fixture()
def provider() -> OpenMeteo:
    return OpenMeteo(MirrorClient({}), get_settings())


HYDERABAD = GeoPoint(
    name="Hyderabad", admin1="Telangana", country="India", country_code="IN",
    lat=17.38405, lon=78.45636, timezone="Asia/Kolkata", elevation_m=515.0,
)
IST = ZoneInfo("Asia/Kolkata")


# --- current conditions ------------------------------------------------------
def test_current_matches_the_live_response(provider, forecast):
    current = provider._current(forecast, IST, HYDERABAD)
    assert current is not None
    assert current.temp_c == 25.3
    assert current.feels_like_c == 25.5
    assert current.humidity_pct == 50
    assert current.pressure_hpa == 1016.5
    assert current.wind_kph == 8.5
    assert current.wind_dir_deg == 107
    assert current.wind_gust_kph == 23.0
    assert current.cloud_cover_pct == 81
    assert current.precip_mm == 0.0
    # WMO 3 is overcast, whatever the cloud fraction says.
    assert current.condition.code == Condition.OVERCAST
    assert current.condition.raw == 3
    assert current.is_day is False          # 19:45 IST
    # Dew point is derived: 25.3 °C at 50 % RH -> ~14.1 °C, and Open-Meteo's own
    # hourly dew point for that hour is 14.0.
    assert current.dew_point_c == pytest.approx(14.0, abs=0.6)
    assert current.time == datetime(2026, 12, 23, 19, 45, tzinfo=IST)


def test_wind_direction_is_trended_correctly(provider, forecast):
    # 107° is east-south-east, not "ESE-ish": the compass bands are 22.5° wide.
    assert provider._current(forecast, IST, HYDERABAD).wind_dir_cardinal == "ESE"


# --- daily -------------------------------------------------------------------
def test_daily_matches_the_live_response(provider, forecast):
    days = provider._daily(forecast, IST, 3)
    assert [d.date.isoformat() for d in days] == ["2026-12-23", "2026-12-24", "2026-12-25"]
    assert [d.temp_max_c for d in days] == [29.0, 27.6, 27.5]
    assert [d.temp_min_c for d in days] == [18.7, 18.3, 18.0]
    first = days[0]
    assert first.sunrise == datetime(2026, 12, 23, 6, 42, tzinfo=IST)
    assert first.sunset == datetime(2026, 12, 23, 17, 47, tzinfo=IST)
    assert first.uv_index_max == 6.4
    assert first.precip_mm == 0.0
    assert first.precip_prob_pct == 0
    assert first.wind_max_kph == 9.7
    assert first.wind_gust_kph == 25.2
    assert first.wind_dir_deg == 112
    assert first.condition.code == Condition.OVERCAST
    # daylight_duration is served in seconds; 39915.72 s is 11 h 5 m 15 s.
    assert first.day_length_seconds == 39915


def test_sunrise_sunset_agree_with_the_local_solver(provider, forecast):
    """Open-Meteo publishes sunrise/sunset; we solve them. They must agree.

    This is the strongest astronomy check in the suite: an independent implementation,
    another hemisphere, and a real date -- not an almanac transcription.
    """
    day = provider._daily(forecast, IST, 3)[0]
    solved = compute_astro(date(2026, 12, 23), HYDERABAD.lat, HYDERABAD.lon, IST)
    assert abs((solved.sunrise - day.sunrise).total_seconds()) < 120
    assert abs((solved.sunset - day.sunset).total_seconds()) < 120


# --- hourly ------------------------------------------------------------------
def test_hourly_matches_the_live_response(provider, forecast):
    hours = provider._hourly(forecast, IST, HYDERABAD, 24, since=None)
    assert len(hours) == 24
    assert hours[0].time == datetime(2026, 12, 23, 0, 0, tzinfo=IST)
    assert hours[0].temp_c == 21.1
    assert hours[0].humidity_pct == 76
    assert hours[0].dew_point_c == 16.8
    assert hours[0].precip_prob_pct == 0
    assert hours[0].is_day is False
    assert hours[8].is_day is True
    # Peak: 28.9 °C at 14:00, UV 5.2 at that hour; the UV peak is 6.4 at noon.
    assert hours[14].temp_c == 28.9
    assert hours[12].uv_index == 6.4
    # Visibility is metres upstream and kilometres canonically.
    assert hours[0].visibility_km == pytest.approx(9.5)
    assert hours[12].visibility_km == pytest.approx(14.96)
    assert hours[0].wind_kph == 7.0
    assert hours[0].wind_gust_kph == 17.3


def test_hourly_cut_off_drops_the_past(provider, forecast):
    """The default `since` sentinel keeps only hours from now onwards."""
    future = provider._hourly(forecast, IST, HYDERABAD, 48)
    assert len(future) <= 24
    if future:
        assert future[0].time >= datetime.now(IST).replace(minute=0, second=0, microsecond=0)


# --- air quality -------------------------------------------------------------
def test_air_quality_matches_the_live_response(provider):
    air = provider._air(payload("open_meteo_air_hyderabad.json"), IST)
    assert air.aqi_us == 147
    assert air.aqi_eu == 58
    assert air.aqi_category == "unhealthy_sensitive"
    assert air.pm2_5_ugm3 == 47.0
    assert air.pm10_ugm3 == 51.7
    assert air.o3_ugm3 == 103.0
    assert air.no2_ugm3 == 12.4
    assert air.so2_ugm3 == 14.7
    assert air.co_ugm3 == 656.0
    # December in Hyderabad: every pollen series is genuinely null, not absent.
    assert air.pollen_grass is None
    assert air.pollen_birch is None
    assert air.time == datetime(2026, 12, 23, 19, 30, tzinfo=IST)


# --- marine ------------------------------------------------------------------
def test_marine_matches_the_live_response(provider):
    sea = provider._marine(payload("open_meteo_marine_karachi.json"), ZoneInfo("Asia/Karachi"))
    assert sea.wave_height_m == 0.48
    assert sea.wave_period_s == 14.7
    assert sea.wave_direction_deg == 189
    assert sea.water_temp_c == 23.2


# --- geocoding ---------------------------------------------------------------
async def test_geocoding_matches_the_live_response(provider):
    provider.client = MirrorClient({"geocode": payload("open_meteo_geocode_hyderabad.json")})
    results = await provider.geocode("Hyderabad", limit=3)
    assert len(results) == 3
    top = results[0]
    assert (top.name, top.admin1, top.country_code) == ("Hyderabad", "Telangana", "IN")
    assert top.lat == pytest.approx(17.38405)
    assert top.timezone == "Asia/Kolkata"
    assert top.population == 6993262
    # The second match is the Sindh city with its diacritics intact -- do not fold them.
    assert results[1].name == "Hyderābād"
    assert (results[1].admin1, results[1].country_code) == ("Sindh", "PK")


# --- history (archive model) -------------------------------------------------
async def test_history_matches_the_archive_response(provider):
    provider.client = MirrorClient({"archive": payload("open_meteo_archive_london_full.json")})
    london = GeoPoint(name="London", country_code="GB", lat=51.5074, lon=-0.1278,
                      timezone="Europe/London")
    days, hours, source = await provider.history(london, date(2026, 12, 1), date(2026, 12, 1))
    assert len(days) == 1
    day = days[0]
    assert day.date == date(2026, 12, 1)
    assert (day.temp_max_c, day.temp_min_c) == (13.0, 10.5)
    assert day.precip_mm == 7.8
    assert day.precip_hours == 17.0
    assert day.condition.code == from_wmo(55)          # dense drizzle
    assert day.wind_max_kph == 21.2
    assert day.wind_gust_kph == 49.3
    assert day.sunrise == datetime(2026, 12, 1, 7, 43, tzinfo=ZoneInfo("Europe/London"))
    assert day.day_length_seconds == 29472
    # 24 archive hours, no "now" cut-off.
    assert len(hours) == 24
    assert hours[0].temp_c == 10.6 and hours[0].humidity_pct == 92
    assert hours[3].precip_mm == 1.0
    assert source.raw_url is not None or source.fixture is False


async def test_history_range_guards(provider):
    provider.client = MirrorClient({"archive": payload("open_meteo_archive_london_full.json")})
    london = GeoPoint(name="London", lat=51.5, lon=-0.12, timezone="Europe/London")
    with pytest.raises(ValueError):
        await provider.history(london, date(2026, 12, 5), date(2026, 12, 1))
    with pytest.raises(ValueError):
        await provider.history(london, date(1900, 1, 1), date(1900, 1, 2))
    with pytest.raises(ValueError):
        await provider.history(london, date(2020, 1, 1), date(2022, 1, 1))


# --- the adapter agrees with itself across the whole payload -----------------
def test_daily_extremes_bound_the_hourly_series(provider, forecast):
    """A transcription or parsing slip shows up here: the daily envelope must contain
    every hourly value it was aggregated from."""
    days = provider._daily(forecast, IST, 3)
    hours = provider._hourly(forecast, IST, HYDERABAD, 24, since=None)
    for day in days:
        same_day = [h.temp_c for h in hours if h.time.date() == day.date]
        if same_day:
            assert day.temp_min_c <= min(same_day) <= max(same_day) <= day.temp_max_c
