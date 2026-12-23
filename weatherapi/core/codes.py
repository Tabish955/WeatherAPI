"""Condition-code normalisation: the Rosetta stone of this project.

Every publisher invents its own weather vocabulary. AccuWeather ships icon ids 1-44,
weather.com ships 1-48, the Met Office ships 0-30, the BBC ships its own 0-31 set,
MSN ships skycodes, Open-Meteo and MET Norway ship WMO 4677 codes. None of them agree
on what "partly cloudy" means at night.

This module maps all of them onto one small enum (:class:`Condition`) with a stable
icon slug, a human label, a group and a severity rank. Anything the tables do not
recognise lands on ``UNKNOWN`` rather than raising: a weather API must never 500
because a publisher added a new integer.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class Condition(str, Enum):
    CLEAR = "clear"
    MOSTLY_CLEAR = "mostly_clear"
    PARTLY_CLOUDY = "partly_cloudy"
    MOSTLY_CLOUDY = "mostly_cloudy"
    CLOUDY = "cloudy"
    OVERCAST = "overcast"
    FOG = "fog"
    MIST = "mist"
    HAZE = "haze"
    SMOKE = "smoke"
    DUST = "dust"
    WINDY = "windy"
    DRIZZLE = "drizzle"
    LIGHT_RAIN = "light_rain"
    RAIN = "rain"
    HEAVY_RAIN = "heavy_rain"
    SHOWERS = "showers"
    HEAVY_SHOWERS = "heavy_showers"
    THUNDERSTORM = "thunderstorm"
    SEVERE_THUNDERSTORM = "severe_thunderstorm"
    HAIL = "hail"
    SLEET = "sleet"
    FREEZING_RAIN = "freezing_rain"
    LIGHT_SNOW = "light_snow"
    SNOW = "snow"
    HEAVY_SNOW = "heavy_snow"
    BLIZZARD = "blizzard"
    ICE_PELLETS = "ice_pellets"
    TORNADO = "tornado"
    UNKNOWN = "unknown"

    @property
    def info(self) -> "ConditionInfo":
        return INFO[self]

    @property
    def label(self) -> str:
        return INFO[self].label

    @property
    def icon(self) -> str:
        return INFO[self].icon

    @property
    def severity(self) -> int:
        return SEVERITY[self]

    @property
    def is_precipitation(self) -> bool:
        return INFO[self].group == "precipitation" or INFO[self].group == "severe"


@dataclass(frozen=True)
class ConditionInfo:
    label: str
    icon: str   # stable slug; a UI maps it to a glyph or an image
    group: str  # clear | cloud | fog | dust | precipitation | severe


INFO: dict[Condition, ConditionInfo] = {
    Condition.CLEAR: ConditionInfo("Clear sky", "clear", "clear"),
    Condition.MOSTLY_CLEAR: ConditionInfo("Mostly clear", "mostly-clear", "clear"),
    Condition.PARTLY_CLOUDY: ConditionInfo("Partly cloudy", "partly-cloudy", "cloud"),
    Condition.MOSTLY_CLOUDY: ConditionInfo("Mostly cloudy", "mostly-cloudy", "cloud"),
    Condition.CLOUDY: ConditionInfo("Cloudy", "cloudy", "cloud"),
    Condition.OVERCAST: ConditionInfo("Overcast", "overcast", "cloud"),
    Condition.FOG: ConditionInfo("Fog", "fog", "fog"),
    Condition.MIST: ConditionInfo("Mist", "mist", "fog"),
    Condition.HAZE: ConditionInfo("Haze", "haze", "fog"),
    Condition.SMOKE: ConditionInfo("Smoke", "smoke", "dust"),
    Condition.DUST: ConditionInfo("Dust or sand", "dust", "dust"),
    Condition.WINDY: ConditionInfo("Windy", "windy", "cloud"),
    Condition.DRIZZLE: ConditionInfo("Drizzle", "drizzle", "precipitation"),
    Condition.LIGHT_RAIN: ConditionInfo("Light rain", "light-rain", "precipitation"),
    Condition.RAIN: ConditionInfo("Rain", "rain", "precipitation"),
    Condition.HEAVY_RAIN: ConditionInfo("Heavy rain", "heavy-rain", "precipitation"),
    Condition.SHOWERS: ConditionInfo("Showers", "showers", "precipitation"),
    Condition.HEAVY_SHOWERS: ConditionInfo("Heavy showers", "heavy-showers", "precipitation"),
    Condition.THUNDERSTORM: ConditionInfo("Thunderstorm", "thunderstorm", "severe"),
    Condition.SEVERE_THUNDERSTORM: ConditionInfo("Severe thunderstorm", "severe-thunderstorm", "severe"),
    Condition.HAIL: ConditionInfo("Hail", "hail", "severe"),
    Condition.SLEET: ConditionInfo("Sleet", "sleet", "precipitation"),
    Condition.FREEZING_RAIN: ConditionInfo("Freezing rain", "freezing-rain", "severe"),
    Condition.LIGHT_SNOW: ConditionInfo("Light snow", "light-snow", "precipitation"),
    Condition.SNOW: ConditionInfo("Snow", "snow", "precipitation"),
    Condition.HEAVY_SNOW: ConditionInfo("Heavy snow", "heavy-snow", "precipitation"),
    Condition.BLIZZARD: ConditionInfo("Blizzard", "blizzard", "severe"),
    Condition.ICE_PELLETS: ConditionInfo("Ice pellets", "ice-pellets", "severe"),
    Condition.TORNADO: ConditionInfo("Tornado", "tornado", "severe"),
    Condition.UNKNOWN: ConditionInfo("Unknown", "unknown", "unknown"),
}

# How disruptive a condition is. Used when providers disagree: for safety surfaces we
# prefer the more severe reading and report the disagreement explicitly.
SEVERITY: dict[Condition, int] = {
    Condition.CLEAR: 1, Condition.MOSTLY_CLEAR: 1, Condition.PARTLY_CLOUDY: 2,
    Condition.MOSTLY_CLOUDY: 3, Condition.CLOUDY: 4, Condition.OVERCAST: 4,
    Condition.MIST: 5, Condition.HAZE: 5, Condition.SMOKE: 6, Condition.DUST: 6,
    Condition.FOG: 7, Condition.WINDY: 7, Condition.DRIZZLE: 8,
    Condition.LIGHT_RAIN: 9, Condition.RAIN: 10, Condition.SHOWERS: 10,
    Condition.HEAVY_RAIN: 12, Condition.HEAVY_SHOWERS: 12, Condition.SLEET: 12,
    Condition.LIGHT_SNOW: 12, Condition.SNOW: 13, Condition.FREEZING_RAIN: 14,
    Condition.ICE_PELLETS: 14, Condition.HAIL: 15, Condition.HEAVY_SNOW: 15,
    Condition.THUNDERSTORM: 16, Condition.SEVERE_THUNDERSTORM: 18,
    Condition.BLIZZARD: 19, Condition.TORNADO: 20, Condition.UNKNOWN: 0,
}


def _table(mapping: dict[int, Condition]) -> dict[int, Condition]:
    return {int(k): v for k, v in mapping.items()}


# --- WMO 4677: Open-Meteo, MET Norway, NOAA, most national meteorological services
WMO: dict[int, Condition] = _table({
    0: Condition.CLEAR, 1: Condition.MOSTLY_CLEAR,
    2: Condition.PARTLY_CLOUDY, 3: Condition.OVERCAST,
    45: Condition.FOG, 48: Condition.FOG,                       # 48 = depositing rime fog
    51: Condition.DRIZZLE, 53: Condition.DRIZZLE, 55: Condition.DRIZZLE,
    56: Condition.FREEZING_RAIN, 57: Condition.FREEZING_RAIN,
    61: Condition.LIGHT_RAIN, 63: Condition.RAIN, 65: Condition.HEAVY_RAIN,
    66: Condition.FREEZING_RAIN, 67: Condition.FREEZING_RAIN,
    71: Condition.LIGHT_SNOW, 73: Condition.SNOW, 75: Condition.HEAVY_SNOW,
    77: Condition.SNOW,                                         # snow grains
    80: Condition.SHOWERS, 81: Condition.SHOWERS, 82: Condition.HEAVY_SHOWERS,
    85: Condition.SNOW, 86: Condition.HEAVY_SNOW,               # snow showers
    95: Condition.THUNDERSTORM, 96: Condition.SEVERE_THUNDERSTORM,
    99: Condition.SEVERE_THUNDERSTORM,
})

# --- weather.com / Weather Underground icon codes 1-48 ------------------------
WEATHER_COM: dict[int, Condition] = _table({
    1: Condition.CLEAR, 2: Condition.MOSTLY_CLEAR,
    3: Condition.PARTLY_CLOUDY, 4: Condition.PARTLY_CLOUDY,
    5: Condition.MOSTLY_CLOUDY, 6: Condition.CLOUDY,
    7: Condition.CLOUDY, 8: Condition.OVERCAST,
    9: Condition.DRIZZLE, 10: Condition.LIGHT_RAIN,
    11: Condition.RAIN, 12: Condition.RAIN,
    13: Condition.SHOWERS, 14: Condition.LIGHT_RAIN,
    15: Condition.SHOWERS, 16: Condition.SNOW,
    17: Condition.THUNDERSTORM, 18: Condition.SHOWERS,
    19: Condition.PARTLY_CLOUDY, 20: Condition.FOG,
    21: Condition.HAZE, 22: Condition.SMOKE,
    23: Condition.WINDY, 24: Condition.WINDY,
    25: Condition.ICE_PELLETS, 26: Condition.OVERCAST,
    27: Condition.MOSTLY_CLOUDY, 28: Condition.MOSTLY_CLOUDY,
    29: Condition.PARTLY_CLOUDY, 30: Condition.PARTLY_CLOUDY,
    31: Condition.CLEAR, 32: Condition.CLEAR,
    33: Condition.MOSTLY_CLEAR, 34: Condition.MOSTLY_CLEAR,
    35: Condition.PARTLY_CLOUDY, 36: Condition.CLEAR,
    37: Condition.THUNDERSTORM, 38: Condition.THUNDERSTORM,
    39: Condition.SHOWERS, 40: Condition.HEAVY_RAIN,
    41: Condition.SNOW, 42: Condition.HEAVY_SNOW,
    43: Condition.BLIZZARD, 44: Condition.OVERCAST,
    45: Condition.SHOWERS, 46: Condition.SHOWERS,
    47: Condition.THUNDERSTORM, 48: Condition.ICE_PELLETS,
})

# --- Met Office DataPoint / weather.metoffice.gov.uk "significant weather" 0-30 -
METOFFICE: dict[int, Condition] = _table({
    0: Condition.CLEAR, 1: Condition.CLEAR,
    2: Condition.PARTLY_CLOUDY, 3: Condition.PARTLY_CLOUDY,
    4: Condition.MOSTLY_CLOUDY, 5: Condition.MIST,
    6: Condition.FOG, 7: Condition.CLOUDY,
    8: Condition.OVERCAST, 9: Condition.LIGHT_RAIN,
    10: Condition.RAIN, 11: Condition.DRIZZLE,
    12: Condition.MOSTLY_CLOUDY, 13: Condition.OVERCAST,
    14: Condition.HEAVY_SHOWERS, 15: Condition.HEAVY_RAIN,
    16: Condition.SLEET, 17: Condition.SLEET,
    18: Condition.SLEET, 19: Condition.SLEET,
    20: Condition.LIGHT_SNOW, 21: Condition.SNOW,
    22: Condition.HEAVY_SNOW, 23: Condition.HEAVY_SNOW,
    24: Condition.SLEET, 25: Condition.SLEET,
    26: Condition.HAIL, 27: Condition.HAIL,
    28: Condition.HAIL, 29: Condition.HAIL,
    30: Condition.THUNDERSTORM,
})

# --- BBC weather "weatherType" (0-31, as published by the broker API) ---------
BBC: dict[int, Condition] = _table({
    0: Condition.CLEAR, 1: Condition.CLEAR,
    2: Condition.PARTLY_CLOUDY, 3: Condition.PARTLY_CLOUDY,
    4: Condition.MOSTLY_CLOUDY, 5: Condition.MIST,
    6: Condition.FOG, 7: Condition.CLOUDY,
    8: Condition.OVERCAST, 9: Condition.LIGHT_RAIN,
    10: Condition.RAIN, 11: Condition.DRIZZLE,
    12: Condition.MOSTLY_CLOUDY, 13: Condition.OVERCAST,
    14: Condition.HEAVY_SHOWERS, 15: Condition.HEAVY_RAIN,
    16: Condition.SLEET, 17: Condition.SLEET,
    18: Condition.SLEET, 19: Condition.SLEET,
    20: Condition.LIGHT_SNOW, 21: Condition.SNOW,
    22: Condition.HEAVY_SNOW, 23: Condition.HEAVY_SNOW,
    24: Condition.SLEET, 25: Condition.SLEET,
    26: Condition.HAIL, 27: Condition.HAIL,
    28: Condition.HAIL, 29: Condition.HAIL,
    30: Condition.THUNDERSTORM, 31: Condition.THUNDERSTORM,
})

# --- AccuWeather icon ids 1-44 ------------------------------------------------
ACCUWEATHER: dict[int, Condition] = _table({
    1: Condition.CLEAR, 2: Condition.MOSTLY_CLEAR,
    3: Condition.PARTLY_CLOUDY, 4: Condition.PARTLY_CLOUDY,
    5: Condition.HAZE, 6: Condition.MOSTLY_CLOUDY,
    7: Condition.CLOUDY, 8: Condition.OVERCAST,
    9: Condition.DRIZZLE, 10: Condition.LIGHT_RAIN,
    11: Condition.FOG, 12: Condition.SHOWERS,
    13: Condition.SHOWERS, 14: Condition.SHOWERS,
    15: Condition.THUNDERSTORM, 16: Condition.THUNDERSTORM,
    17: Condition.THUNDERSTORM, 18: Condition.RAIN,
    19: Condition.LIGHT_SNOW, 20: Condition.LIGHT_SNOW,
    21: Condition.LIGHT_SNOW, 22: Condition.SNOW,
    23: Condition.SNOW, 24: Condition.ICE_PELLETS,
    25: Condition.SLEET, 26: Condition.FREEZING_RAIN,
    27: Condition.SLEET, 28: Condition.SLEET,
    29: Condition.RAIN, 30: Condition.CLEAR,          # 30 = hot
    31: Condition.CLEAR,                              # 31 = cold
    32: Condition.WINDY, 33: Condition.CLEAR,          # 33 = clear night
    34: Condition.MOSTLY_CLEAR, 35: Condition.PARTLY_CLOUDY,
    36: Condition.MOSTLY_CLOUDY, 37: Condition.HAZE,
    38: Condition.CLOUDY, 39: Condition.SHOWERS,
    40: Condition.SHOWERS, 41: Condition.THUNDERSTORM,
    42: Condition.THUNDERSTORM, 43: Condition.WINDY,
    44: Condition.SNOW,
})

# --- MSN weather skycodes (strings; the numeric ids seen in the app map here too) --
MSN: dict[str, Condition] = {
    "sunny": Condition.CLEAR, "clear": Condition.CLEAR,
    "mostlySunny": Condition.MOSTLY_CLEAR, "mostlyClear": Condition.MOSTLY_CLEAR,
    "partlySunny": Condition.PARTLY_CLOUDY, "partlyClear": Condition.PARTLY_CLOUDY,
    "mostlyCloudy": Condition.MOSTLY_CLOUDY, "cloudy": Condition.CLOUDY,
    "overcast": Condition.OVERCAST, "fog": Condition.FOG, "haze": Condition.HAZE,
    "smoke": Condition.SMOKE, "dust": Condition.DUST, "windy": Condition.WINDY,
    "drizzle": Condition.DRIZZLE, "lightRain": Condition.LIGHT_RAIN,
    "rain": Condition.RAIN, "heavyRain": Condition.HEAVY_RAIN,
    "showers": Condition.SHOWERS, "thunderstorm": Condition.THUNDERSTORM,
    "hail": Condition.HAIL, "sleet": Condition.SLEET,
    "flurries": Condition.LIGHT_SNOW, "lightSnow": Condition.LIGHT_SNOW,
    "snow": Condition.SNOW, "heavySnow": Condition.HEAVY_SNOW,
    "blizzard": Condition.BLIZZARD, "tornado": Condition.TORNADO,
    "ice": Condition.ICE_PELLETS, "freezingRain": Condition.FREEZING_RAIN,
}
MSN_NUMERIC: dict[int, Condition] = _table({
    1: Condition.CLEAR, 2: Condition.MOSTLY_CLEAR, 3: Condition.PARTLY_CLOUDY,
    4: Condition.MOSTLY_CLOUDY, 5: Condition.CLOUDY, 6: Condition.FOG,
    7: Condition.HAZE, 8: Condition.WINDY, 9: Condition.DRIZZLE,
    10: Condition.LIGHT_RAIN, 11: Condition.RAIN, 12: Condition.SHOWERS,
    13: Condition.THUNDERSTORM, 14: Condition.SLEET, 15: Condition.LIGHT_SNOW,
    16: Condition.SNOW, 17: Condition.HEAVY_SNOW, 18: Condition.HAIL,
    19: Condition.OVERCAST, 20: Condition.BLIZZARD,
})

# --- Text sniffing, for publishers that only give a sentence -------------------
_TEXT_HINTS: tuple[tuple[tuple[str, ...], Condition], ...] = (
    (("thunder", "t-storm", "tstorm", "storm"), Condition.THUNDERSTORM),
    (("freezing", "freezing rain", "ice storm", "zr"), Condition.FREEZING_RAIN),
    (("blizzard",), Condition.BLIZZARD),
    (("hail",), Condition.HAIL),
    (("heavy snow",), Condition.HEAVY_SNOW),
    (("snow", "flurr", "sleet", "wintry"), Condition.SNOW),
    (("heavy rain",), Condition.HEAVY_RAIN),
    (("shower",), Condition.SHOWERS),
    (("drizzle", "light rain", "patchy rain", "light drizzle"), Condition.DRIZZLE),
    (("rain", "wet"), Condition.RAIN),
    (("fog",), Condition.FOG),
    (("mist", "murky"), Condition.MIST),
    (("haze", "hazy"), Condition.HAZE),
    (("smoke",), Condition.SMOKE),
    (("dust", "sand"), Condition.DUST),
    (("wind", "gale", "breezy"), Condition.WINDY),
    (("overcast",), Condition.OVERCAST),
    (("mostly cloudy", "considerable cloud"), Condition.MOSTLY_CLOUDY),
    (("partly", "scattered cloud", "sunny intervals", "broken cloud"), Condition.PARTLY_CLOUDY),
    (("cloud",), Condition.CLOUDY),
    (("clear", "sunny", "sunshine", "fair"), Condition.CLEAR),
)


def from_wmo(code: int | str | None) -> Condition:
    try:
        return WMO.get(int(code), Condition.UNKNOWN)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return Condition.UNKNOWN


def from_weather_com(code: int | str | None) -> Condition:
    try:
        return WEATHER_COM.get(int(code), Condition.UNKNOWN)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return Condition.UNKNOWN


def from_metoffice(code: int | str | None) -> Condition:
    try:
        return METOFFICE.get(int(code), Condition.UNKNOWN)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return Condition.UNKNOWN


def from_bbc(code: int | str | None) -> Condition:
    try:
        return BBC.get(int(code), Condition.UNKNOWN)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return Condition.UNKNOWN


def from_accuweather(code: int | str | None) -> Condition:
    try:
        return ACCUWEATHER.get(int(code), Condition.UNKNOWN)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return Condition.UNKNOWN


def from_msn(code: int | str | None) -> Condition:
    if code is None:
        return Condition.UNKNOWN
    if isinstance(code, str) and not code.isdigit():
        if code in MSN:
            return MSN[code]
        # Publishers are inconsistent about casing ("PartlyClear" vs "partlyClear").
        lowered = code[:1].lower() + code[1:]
        for candidate in (lowered, code.lower()):
            for name, condition in MSN.items():
                if name.lower() == candidate.lower():
                    return condition
        return Condition.UNKNOWN
    try:
        return MSN_NUMERIC.get(int(code), Condition.UNKNOWN)
    except (TypeError, ValueError):
        return Condition.UNKNOWN


def from_text(text: str | None) -> Condition:
    """Last resort: read the publisher's own words.

    ``_TEXT_HINTS`` is ordered from most specific (and most severe) to most generic, and
    the first hit wins. That ordering is the whole trick: "Light rain shower" must map to
    *showers*, not to the "light rain" substring inside it.
    """
    if not text:
        return Condition.UNKNOWN
    low = text.lower()
    for needles, cond in _TEXT_HINTS:
        for needle in needles:
            if needle in low:
                return cond
    return Condition.UNKNOWN


def from_any(code: int | str | None, default: Condition = Condition.UNKNOWN) -> Condition:
    """Best-effort across every table, for providers we have not fully pinned down."""
    if code is None:
        return default
    cond = from_msn(code)
    if cond is not Condition.UNKNOWN:
        return cond
    for fn in (from_wmo, from_weather_com, from_metoffice, from_bbc, from_accuweather):
        cond = fn(code)
        if cond is not Condition.UNKNOWN:
            return cond
    return from_text(str(code)) or default


def merge_conditions(conditions: list[Condition]) -> Condition:
    """Combine several providers' verdicts for the same hour.

    Majority wins; on a tie, the more severe reading wins (a forecast that misses a
    thunderstorm is worse than one that over-warns), and the caller records the spread.
    """
    if not conditions:
        return Condition.UNKNOWN
    known = [c for c in conditions if c is not Condition.UNKNOWN]
    if not known:
        return Condition.UNKNOWN
    counts: dict[Condition, int] = {}
    for c in known:
        counts[c] = counts.get(c, 0) + 1
    top = max(counts.values())
    tied = [c for c, n in counts.items() if n == top]
    return max(tied, key=lambda c: c.severity)
