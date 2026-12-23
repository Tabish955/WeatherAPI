"""Condition-code normalisation is the highest-risk code in the project.

If these tables drift, every provider silently mislabels the sky. So they are pinned
here with concrete, real codes from each publisher's own vocabulary.
"""

from __future__ import annotations

import pytest

from weatherapi.core.codes import (BBC, METOFFICE, SEVERITY, WMO, Condition, from_any,
                                   from_bbc, from_metoffice, from_msn, from_text,
                                   from_weather_com, from_wmo, merge_conditions)


@pytest.mark.parametrize("code,expected", [
    (0, Condition.CLEAR),        # clear sky
    (1, Condition.MOSTLY_CLEAR),
    (2, Condition.PARTLY_CLOUDY),
    (3, Condition.OVERCAST),
    (45, Condition.FOG),
    (51, Condition.DRIZZLE),
    (63, Condition.RAIN),
    (65, Condition.HEAVY_RAIN),
    (66, Condition.FREEZING_RAIN),
    (73, Condition.SNOW),
    (75, Condition.HEAVY_SNOW),
    (82, Condition.HEAVY_SHOWERS),
    (95, Condition.THUNDERSTORM),
    (99, Condition.SEVERE_THUNDERSTORM),
])
def test_wmo_table(code, expected):
    assert from_wmo(code) is expected


@pytest.mark.parametrize("code,expected", [
    (1, Condition.CLEAR), (16, Condition.SNOW), (26, Condition.OVERCAST),
    (39, Condition.SHOWERS), (42, Condition.HEAVY_SNOW), (48, Condition.ICE_PELLETS),
])
def test_weather_com_table(code, expected):
    assert from_weather_com(code) is expected


@pytest.mark.parametrize("code", [0, 1, 3, 8, 11, 13, 15, 21, 23, 30])
def test_metoffice_and_bbc_tables_are_consistent(code):
    """The BBC's broker API re-publishes Met Office codes for the overlapping range."""
    assert from_metoffice(code) is from_bbc(code)


def test_metoffice_severe_codes():
    assert from_metoffice(30) is Condition.THUNDERSTORM
    assert from_metoffice(23) is Condition.HEAVY_SNOW


def test_msn_accepts_names_and_numbers():
    assert from_msn("heavyRain") is Condition.HEAVY_RAIN
    assert from_msn("PartlyClear") is from_msn("partlyClear")
    assert from_msn(15) is Condition.LIGHT_SNOW
    assert from_msn(None) is Condition.UNKNOWN


def test_unknown_codes_never_raise():
    for junk in (None, "", "banana", 9999, -1, {}, []):
        assert isinstance(from_wmo(junk), Condition)
        assert isinstance(from_weather_com(junk), Condition)
        assert isinstance(from_metoffice(junk), Condition)
        assert isinstance(from_msn(junk), Condition)


@pytest.mark.parametrize("text,expected", [
    ("Partly cloudy", Condition.PARTLY_CLOUDY),
    ("Sunny intervals", Condition.PARTLY_CLOUDY),
    ("Light rain shower", Condition.SHOWERS),
    ("Heavy snow", Condition.HEAVY_SNOW),
    ("Patchy rain possible", Condition.DRIZZLE),
    ("Thundery outbreaks possible", Condition.THUNDERSTORM),
    ("Overcast", Condition.OVERCAST),
    ("", Condition.UNKNOWN),
])
def test_text_sniffing(text, expected):
    assert from_text(text) is expected


def test_from_any_crosswalks_vocabularies():
    # A stray integer from an unknown publisher still lands somewhere sensible.
    assert from_any(95) is Condition.THUNDERSTORM
    assert from_any("hail") is Condition.HAIL


def test_merge_prefers_majority_then_severity():
    assert merge_conditions([Condition.CLOUDY, Condition.CLOUDY,
                             Condition.PARTLY_CLOUDY]) is Condition.CLOUDY
    # 1-1 tie: the more severe reading wins, because under-warning is the worse error.
    assert merge_conditions([Condition.CLEAR, Condition.THUNDERSTORM]) is Condition.THUNDERSTORM
    assert merge_conditions([]) is Condition.UNKNOWN
    assert merge_conditions([Condition.UNKNOWN]) is Condition.UNKNOWN


def test_severity_ordering_is_sane():
    assert SEVERITY[Condition.CLEAR] < SEVERITY[Condition.CLOUDY] < SEVERITY[Condition.RAIN]
    assert SEVERITY[Condition.RAIN] < SEVERITY[Condition.THUNDERSTORM]
    assert SEVERITY[Condition.TORNADO] == max(SEVERITY.values())


def test_tables_cover_their_publishers_ranges():
    from weatherapi.core.codes import WEATHER_COM

    assert set(range(0, 31)) <= set(METOFFICE)      # 0-30 all mapped
    assert set(range(1, 49)) <= set(WEATHER_COM)    # 1-48 all mapped
    assert BBC[30] is Condition.THUNDERSTORM and WMO[95] is Condition.THUNDERSTORM


def test_condition_metadata_is_complete():
    for condition in Condition:
        info = condition.info
        assert info.label and info.icon and info.group
        assert condition.severity >= 0
