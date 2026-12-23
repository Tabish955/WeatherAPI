"""Units, derived meteorology, and the astronomy solver.

The astronomy tests are the interesting ones: they are checked against times that
timeanddate.com and the US Naval Observatory publish, which is exactly the standard a
weather API is held to.
"""

from __future__ import annotations

from datetime import date

import pytest

from weatherapi.core.astro import (compute_astro, moon_phase, resolve_tz,
                                   solar_position_alt_az)
from weatherapi.core.units import (UnitSystem, apparent_temperature_c, beaufort,
                                  c_to_f, dew_point_c, f_to_c, heat_index_c, hpa_to,
                                  inch_to_mm, kmh_to, knots_to_kmh, mile_to_km,
                                  mm_to, mph_to_kmh, ms_to_kmh, pressure_trend_from_msl,
                                  uv_index_category, wind_chill_c,
                                  wind_direction_compass)


def test_unit_systems_parse_aliases():
    assert UnitSystem.parse("imperial") is UnitSystem.IMPERIAL
    assert UnitSystem.parse("US") is UnitSystem.IMPERIAL
    assert UnitSystem.parse("uk") is UnitSystem.UK
    assert UnitSystem.parse(None) is UnitSystem.METRIC
    with pytest.raises(ValueError):
        UnitSystem.parse("furlongs")


def test_uk_hybrid_is_celsius_with_mph():
    uk = UnitSystem.UK
    assert uk.temperature == "C"
    assert uk.wind_speed == "mph"
    assert uk.precipitation == "mm"


def test_temperature_conversion_round_trip():
    assert c_to_f(0) == 32
    assert c_to_f(100) == 212
    assert f_to_c(32) == 0
    assert f_to_c(c_to_f(21.5)) == pytest.approx(21.5)


def test_speed_conversions():
    assert mph_to_kmh(10) == pytest.approx(16.09344)
    assert ms_to_kmh(10) == pytest.approx(36)
    assert knots_to_kmh(1) == pytest.approx(1.852)
    assert kmh_to(UnitSystem.IMPERIAL, 100) == pytest.approx(62.137, abs=1e-3)
    assert kmh_to(UnitSystem.SCIENTIFIC, 36) == pytest.approx(10)


def test_pressure_precipitation_distance():
    assert hpa_to(UnitSystem.IMPERIAL, 1013.25) == pytest.approx(29.92, abs=0.01)
    assert inch_to_mm(1) == pytest.approx(25.4)
    assert mm_to(UnitSystem.IMPERIAL, 25.4) == pytest.approx(1)
    assert mile_to_km(1) == pytest.approx(1.609344)


def test_beaufort_boundaries():
    assert beaufort(0) == 0
    assert beaufort(4) == 1
    assert beaufort(30) == 5          # 29-38 km/h
    assert beaufort(40) == 6
    assert beaufort(118) == 12
    assert beaufort(None) is None


def test_compass_wraps_correctly():
    assert wind_direction_compass(0) == "N"
    assert wind_direction_compass(359) == "N"
    assert wind_direction_compass(90) == "E"
    assert wind_direction_compass(225) == "SW"
    assert wind_direction_compass(360 * 3) == "N"


def test_derived_meteorology():
    assert dew_point_c(20, 50) == pytest.approx(9.3, abs=0.4)
    assert dew_point_c(20, 0) is None
    assert heat_index_c(20, 50) == 20            # below the validity range
    assert heat_index_c(35, 60) > 40             # brutal, and correctly so
    assert wind_chill_c(20, 20) == 20            # too warm for wind chill
    assert wind_chill_c(-5, 30) < -5
    assert apparent_temperature_c(-5, 80, 30) == wind_chill_c(-5, 30)


def test_pressure_trend_and_uv_categories():
    assert pressure_trend_from_msl(-2.0) == "falling_rapidly"
    assert pressure_trend_from_msl(0.0) == "steady"
    assert pressure_trend_from_msl(2.1) == "rising_rapidly"
    assert [uv_index_category(v) for v in (1, 4, 7, 9, 12)] == [
        "low", "moderate", "high", "very_high", "extreme"]


# --- astronomy, against published values -------------------------------------
def _minutes(value) -> int:
    return value.hour * 60 + value.minute


@pytest.mark.parametrize("lat,lon,tz,day,rise,set_", [
    # timeanddate.com / USNO, London, solstices 2024
    (51.5074, -0.1278, "Europe/London", date(2024, 6, 21), "04:43", "21:21"),
    (51.5074, -0.1278, "Europe/London", date(2024, 12, 21), "08:04", "15:53"),
    # Southern hemisphere, same solstice, flipped seasons
    (-33.8688, 151.2093, "Australia/Sydney", date(2024, 12, 21), "05:41", "20:05"),
    # Equator
    (1.3521, 103.8198, "Asia/Singapore", date(2024, 3, 20), "07:07", "19:16"),
])
def test_sunrise_sunset_match_published_times(lat, lon, tz, day, rise, set_):
    """Published almanac times are rounded to the minute, so ±1 minute is the bar."""
    astro = compute_astro(day, lat, lon, resolve_tz(tz))
    assert astro.sunrise is not None and astro.sunset is not None
    expected_rise = int(rise[:2]) * 60 + int(rise[3:])
    expected_set = int(set_[:2]) * 60 + int(set_[3:])
    assert abs(_minutes(astro.sunrise) - expected_rise) <= 1, f"sunrise {astro.sunrise}"
    assert abs(_minutes(astro.sunset) - expected_set) <= 1, f"sunset {astro.sunset}"


def test_day_length_is_consistent_with_events():
    astro = compute_astro(date(2024, 6, 21), 51.5074, -0.1278, resolve_tz("Europe/London"))
    assert astro.day_length_seconds == int((astro.sunset - astro.sunrise).total_seconds())
    assert astro.day_length_seconds > 16 * 3600


def test_polar_day_and_night_are_flagged_not_guessed():
    midnight_sun = compute_astro(date(2024, 6, 21), 69.6492, 18.9553, resolve_tz("Europe/Oslo"))
    assert midnight_sun.polar_day and midnight_sun.sunrise is None

    polar_night = compute_astro(date(2024, 12, 21), 69.6492, 18.9553,
                               resolve_tz("Europe/Oslo"))
    assert polar_night.polar_night and polar_night.sunrise is None


def test_twilight_nests_around_sunrise():
    astro = compute_astro(date(2024, 3, 20), 51.5074, -0.1278, resolve_tz("Europe/London"))
    assert astro.astronomical_twilight_begin < astro.nautical_twilight_begin
    assert astro.nautical_twilight_begin < astro.civil_twilight_begin
    assert astro.civil_twilight_begin < astro.sunrise
    assert astro.sunrise < astro.solar_noon < astro.sunset
    assert astro.golden_hour_morning_end < astro.solar_noon


def test_solar_altitude_at_noon_matches_latitude_and_declination():
    # London on the June solstice: 90 - 51.5 + 23.44 = ~61.96 degrees.
    astro = compute_astro(date(2024, 6, 21), 51.5074, -0.1278, resolve_tz("Europe/London"))
    assert astro.max_solar_altitude == pytest.approx(61.96, abs=0.6)


def test_moon_phase_at_a_known_full_moon():
    # Full moon: 2024-06-22 01:08 UTC.
    from datetime import datetime, timezone
    illumination, angle, name = moon_phase(datetime(2024, 6, 22, 1, 8, tzinfo=timezone.utc))
    assert illumination > 0.99
    assert name == "full"
    assert 175 < angle < 185 or angle > 355  # accounts for wrap-around at new moon


def test_moon_phase_at_a_known_new_moon():
    from datetime import datetime, timezone
    illumination, angle, name = moon_phase(datetime(2024, 4, 8, 18, 21, tzinfo=timezone.utc))
    assert illumination < 0.01
    assert name == "new"


def test_moonrise_and_moonset_appear_within_the_day():
    astro = compute_astro(date(2024, 6, 21), 51.5074, -0.1278, resolve_tz("Europe/London"))
    # A full moon near the solstice rises in the evening and sets in the morning.
    assert astro.moonrise is not None
    assert astro.moonset is not None
    assert astro.moonrise.hour >= 18


def test_solar_position_is_finite_everywhere():
    from datetime import datetime, timezone
    for lat in (-89.9, -45, 0, 45, 89.9):
        alt, az = solar_position_alt_az(datetime(2024, 6, 21, 12, tzinfo=timezone.utc),
                                        lat, 0.0)
        assert -90 <= alt <= 90
        assert 0 <= az < 360


def test_timezone_resolution_falls_back_safely():
    assert str(resolve_tz("Europe/London")) == "Europe/London"
    assert str(resolve_tz("Not/AZone")) == "UTC"
    assert str(resolve_tz(None, 5)) == "Etc/GMT-5"
