"""Merging: the part where a weather API either earns trust or quietly lies.

Every test here encodes a decision: outliers get rejected, wind direction averages
circularly, conditions are decided by weighted vote with a severity tie-break, and
disagreement is surfaced rather than hidden.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from weatherapi.core.aggregate import _circular_mean, _weighted_mean
from weatherapi.core.codes import Condition
from weatherapi.core.models import (AirQuality, Alert, ConditionInfo, Current, Day, GeoPoint,
                                   Hour)
from weatherapi.providers.base import ProviderPayload


def _current(temp: float, *, wind: float | None = 10.0, condition: Condition = Condition.CLOUDY,
             humidity: float | None = 70.0) -> Current:
    return Current(temp_c=temp, wind_kph=wind, humidity_pct=humidity,
                   condition=ConditionInfo.make(condition),
                   time=datetime(2024, 5, 1, 12, tzinfo=timezone.utc))


def _payload(provider: str, **kwargs) -> ProviderPayload:
    payload = ProviderPayload(provider=provider)
    if "current" in kwargs:
        payload.current = kwargs["current"]
    if "hourly" in kwargs:
        payload.hourly = kwargs["hourly"]
        payload.sections.add("hourly")
    if "daily" in kwargs:
        payload.daily = kwargs["daily"]
        payload.sections.add("daily")
    if "alerts" in kwargs:
        payload.alerts = kwargs["alerts"]
    if "air" in kwargs:
        payload.air_quality = kwargs["air"]
    return payload


# --- primitives ---------------------------------------------------------------
def test_weighted_mean_rejects_a_stuck_sensor():
    value, spread = _weighted_mean([(20.0, 1.0), (21.0, 1.0), (22.0, 1.0), (48.0, 0.6)], 3.0)
    assert 20.5 < value < 22.5, "the 48 C reading must not drag the answer"
    assert spread == pytest.approx(28.0)


def test_weighted_mean_respects_weights():
    value, _ = _weighted_mean([(10.0, 3.0), (20.0, 1.0)], 10.0)
    assert value == pytest.approx(12.5)


def test_circular_mean_handles_the_wrap():
    assert _circular_mean([(350.0, 1.0), (10.0, 1.0)]) == pytest.approx(0.0, abs=0.5)
    assert _circular_mean([(80.0, 1.0), (100.0, 1.0)]) == pytest.approx(90.0, abs=0.5)


# --- section merges -----------------------------------------------------------
async def test_current_merge_produces_consensus_and_keeps_disagreements(engine):
    models = [_current(21.0, condition=Condition.PARTLY_CLOUDY),
              _current(21.4, condition=Condition.PARTLY_CLOUDY),
              _current(30.0, condition=Condition.CLEAR)]
    merged, agreements, disagreements = engine._merge_section(
        models, [1.0, 1.0, 0.9], ["a", "b", "c"])
    assert merged is not None
    assert 20.8 <= merged.temp_c <= 22.0
    assert merged.condition.code is Condition.PARTLY_CLOUDY       # 2 votes to 1
    assert disagreements, "a 9 C spread must be reported"
    temp_agreement = next(a for a in agreements if a.field == "temp_c")
    assert temp_agreement.n == 3
    assert set(temp_agreement.values) == {"a", "b", "c"}
    assert temp_agreement.agreement < 0.5


async def test_condition_vote_falls_back_to_severity_on_a_tie(engine):
    merged, _, _ = engine._merge_section(
        [_current(20, condition=Condition.CLEAR), _current(20, condition=Condition.THUNDERSTORM)],
        [1.0, 1.0], ["a", "b"])
    assert merged.condition.code is Condition.THUNDERSTORM


async def test_hourly_merge_aligns_across_timezones(engine):
    base = datetime(2024, 5, 1, 12, tzinfo=timezone.utc)
    a = _payload("a", hourly=[Hour(time=base, temp_c=12.0, wind_kph=10.0)])
    b = _payload("b", hourly=[Hour(time=base.astimezone(timezone(timedelta(hours=5))),
                                   temp_c=14.0, wind_kph=20.0)])
    hours, agreements, _ = engine._merge_hours([a, b], 4)
    assert len(hours) == 1, "the same UTC hour must collapse into one row"
    assert hours[0].temp_c == pytest.approx(13.0, abs=0.1)
    assert any(f.field == "hourly.temp_c" for f in agreements)


async def test_hourly_merge_keeps_gaps_rather_than_inventing_hours(engine):
    base = datetime(2024, 5, 1, 12, tzinfo=timezone.utc)
    a = _payload("a", hourly=[Hour(time=base, temp_c=12.0)])
    b = _payload("b", hourly=[Hour(time=base + timedelta(hours=3), temp_c=15.0)])
    hours, _, _ = engine._merge_hours([a, b], 24)
    assert len(hours) == 2
    assert hours[0].temp_c == 12.0 and hours[1].temp_c == 15.0


async def test_daily_merge_picks_per_field_sources(engine):
    from datetime import date

    a = _payload("a", daily=[Day(date=date(2024, 5, 1), temp_max_c=20.0, temp_min_c=8.0,
                                 precip_mm=0.0)])
    b = _payload("b", daily=[Day(date=date(2024, 5, 1), temp_max_c=21.0,
                                 precip_prob_pct=60.0)])
    days, _, _ = engine._merge_days([a, b], 3)
    assert len(days) == 1
    assert days[0].temp_max_c == pytest.approx(20.5, abs=0.1)
    assert days[0].precip_prob_pct == 60.0        # gap filled by the only source that had it


async def test_air_quality_merge(engine):
    a = _payload("a", air=AirQuality(aqi_us=30.0, pm2_5_ugm3=7.0))
    b = _payload("b", air=AirQuality(aqi_us=40.0, pm2_5_ugm3=9.0))
    air, agreements = engine._merge_air([a, b])
    assert air.aqi_us == pytest.approx(35.0, abs=0.5)
    assert any(f.field == "aqi_us" for f in agreements)


async def test_alert_dedupe_keeps_the_more_severe_and_merges_areas(engine):
    alert_a = Alert(id="1", title="Yellow rain warning", severity="moderate",
                    areas=["Surrey"], source="weather_com")
    alert_b = Alert(id="2", title="Yellow rain warning", severity="severe",
                    areas=["Kent"], source="msn")
    merged = engine._merge_alerts([_payload("a", alerts=[alert_a]),
                                   _payload("b", alerts=[alert_b])])
    assert len(merged) == 1
    assert merged[0].severity == "severe"
    assert set(merged[0].areas) == {"Surrey", "Kent"}


async def test_alerts_are_ordered_by_severity(engine):
    merged = engine._merge_alerts([
        _payload("a", alerts=[Alert(id="m", title="Minor wind", severity="minor"),
                              Alert(id="x", title="Extreme blizzard", severity="extreme")])])
    assert [a.severity for a in merged] == ["extreme", "minor"]


# --- whole-bundle behaviour ---------------------------------------------------
async def test_bundle_with_no_providers_still_serves_astronomy(engine, settings):
    engine._providers = []
    loc = GeoPoint(name="Nowhere", lat=51.5, lon=-0.12, timezone="Europe/London")
    bundle = await engine.bundle(loc, want={"astro", "daily"}, hours=2, days=2)
    assert bundle.astro and len(bundle.astro) == 2
    assert bundle.astro[0].sunrise is not None
    assert bundle.consensus is not None
    assert any("no provider" in note for note in bundle.consensus.notes)


async def test_bundle_reports_failed_providers_without_failing(engine, london):
    bundle = await engine.bundle(london, want={"current", "hourly", "daily", "astro"},
                                 hours=6, days=3)
    assert bundle.current is not None
    assert bundle.sources, "sources must always be reported"
    failed = [s for s in bundle.sources if not s.ok]
    assert all(s.error for s in failed), "a failed source must say why"


async def test_select_skips_providers_outside_coverage(engine):
    chosen, skipped = engine.select({"current"}, "GB")
    ids = {p.meta.id for p in chosen}
    assert "nws" not in ids
    assert any("nws" in note for note in skipped)


async def test_astronomical_precision_is_attached_to_daily_rows(engine, london):
    bundle = await engine.bundle(london, want={"daily", "astro"}, hours=2, days=3)
    assert bundle.daily
    for day, astro in zip(bundle.daily, bundle.astro):
        assert day.date == astro.date
        assert day.sunrise == astro.sunrise
        assert day.sunset == astro.sunset
