"""Unit algebra.

Rule of the house: every value inside the engine is canonical (SI-ish) and carries
its unit in the field name -- `temp_c`, `wind_kph`, `pressure_hpa`, `precip_mm`.
Conversion happens exactly once, at the edge, in :mod:`weatherapi.core.render`.
That keeps merges honest: you can never accidentally average Fahrenheit with Celsius.
"""

from __future__ import annotations

from enum import Enum

C_PER_F = 5.0 / 9.0
KMH_PER_MPH = 1.609344
KMH_PER_KNOT = 1.852
MM_PER_INCH = 25.4
HPA_PER_INHG = 33.8638866667
KM_PER_MILE = 1.609344
M_PER_FOOT = 0.3048


class UnitSystem(str, Enum):
    """Named output systems. `uk` is the hybrid the Met Office/BBC actually publish:
    Celsius temperatures with mph wind and millimetres of rain."""

    METRIC = "metric"      # C, km/h, hPa, mm, km, cm of snow
    IMPERIAL = "imperial"  # F, mph, inHg, in, miles, in of snow
    UK = "uk"              # C, mph, hPa, mm, miles
    SCIENTIFIC = "scientific"  # C, m/s, hPa, mm, km

    @classmethod
    def parse(cls, value: str | None) -> "UnitSystem":
        if not value:
            return cls.METRIC
        v = value.strip().lower()
        aliases = {
            "metric": cls.METRIC, "si": cls.METRIC, "c": cls.METRIC, "m": cls.METRIC,
            "imperial": cls.IMPERIAL, "us": cls.IMPERIAL, "e": cls.IMPERIAL, "f": cls.IMPERIAL,
            "uk": cls.UK, "gb": cls.UK, "hybrid": cls.UK,
            "scientific": cls.SCIENTIFIC, "ms": cls.SCIENTIFIC, "ms-1": cls.SCIENTIFIC,
        }
        if v not in aliases:
            raise ValueError(f"unknown unit system {value!r}; use metric|imperial|uk|scientific")
        return aliases[v]

    @property
    def temperature(self) -> str:
        return "F" if self is UnitSystem.IMPERIAL else "C"

    @property
    def wind_speed(self) -> str:
        """Preferred wind unit. Engine canonical is km/h; US practice is mph."""
        if self is UnitSystem.IMPERIAL:
            return "mph"
        if self is UnitSystem.UK:
            return "mph"
        if self is UnitSystem.SCIENTIFIC:
            return "m/s"
        return "km/h"

    @property
    def pressure(self) -> str:
        return "inHg" if self is UnitSystem.IMPERIAL else "hPa"

    @property
    def precipitation(self) -> str:
        return "in" if self is UnitSystem.IMPERIAL else "mm"

    @property
    def distance(self) -> str:
        return "mi" if self in (UnitSystem.IMPERIAL, UnitSystem.UK) else "km"

    @property
    def snow_depth(self) -> str:
        return "in" if self is UnitSystem.IMPERIAL else "cm"

    def describe(self) -> dict[str, str]:
        return {
            "system": self.value,
            "temperature": f"°{self.temperature}",
            "wind_speed": self.wind_speed,
            "pressure": self.pressure,
            "precipitation": self.precipitation,
            "distance": self.distance,
            "snow_depth": self.snow_depth,
        }


# --- primitives ---------------------------------------------------------------

def c_to_f(c: float | None) -> float | None:
    return None if c is None else c * 9.0 / 5.0 + 32.0


def f_to_c(f: float | None) -> float | None:
    return None if f is None else (f - 32.0) * C_PER_F


def kmh_to(system: UnitSystem, v: float | None) -> float | None:
    if v is None:
        return None
    if system.wind_speed == "mph":
        return v / KMH_PER_MPH
    if system.wind_speed == "m/s":
        return v / 3.6
    return v


def mph_to_kmh(v: float | None) -> float | None:
    return None if v is None else v * KMH_PER_MPH


def ms_to_kmh(v: float | None) -> float | None:
    return None if v is None else v * 3.6


def knots_to_kmh(v: float | None) -> float | None:
    return None if v is None else v * KMH_PER_KNOT


def hpa_to(system: UnitSystem, v: float | None) -> float | None:
    if v is None:
        return None
    return v / HPA_PER_INHG if system.pressure == "inHg" else v


def inhg_to_hpa(v: float | None) -> float | None:
    return None if v is None else v * HPA_PER_INHG


def mm_to(system: UnitSystem, v: float | None) -> float | None:
    if v is None:
        return None
    return v / MM_PER_INCH if system.precipitation == "in" else v


def inch_to_mm(v: float | None) -> float | None:
    return None if v is None else v * MM_PER_INCH


def km_to(system: UnitSystem, v: float | None) -> float | None:
    if v is None:
        return None
    return v / KM_PER_MILE if system.distance == "mi" else v


def mile_to_km(v: float | None) -> float | None:
    return None if v is None else v * KM_PER_MILE


def pressure_trend_from_msl(delta_hpa: float | None) -> str | None:
    """Classify a 3-hour pressure change (the WMO convention used on synoptic charts)."""
    if delta_hpa is None:
        return None
    if delta_hpa >= 1.6:
        return "rising_rapidly"
    if delta_hpa >= 0.1:
        return "rising"
    if delta_hpa <= -1.6:
        return "falling_rapidly"
    if delta_hpa <= -0.1:
        return "falling"
    return "steady"


# --- derived meteorology ------------------------------------------------------

def beaufort(kmh: float | None) -> int | None:
    """Beaufort force from km/h, using the standard 0-12 thresholds."""
    if kmh is None:
        return None
    # Upper bounds in km/h, exclusive: force 5 covers 29-38, force 6 covers 39-49, etc.
    limits = [1, 6, 12, 20, 29, 39, 50, 62, 75, 89, 103, 118]
    for force, limit in enumerate(limits):
        if kmh < limit:
            return force
    return 12


def wind_direction_compass(deg: float | None) -> str | None:
    """16-point compass. Meteorological convention: the direction wind comes FROM."""
    if deg is None:
        return None
    points = ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE",
              "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW"]
    return points[int((deg % 360) / 22.5 + 0.5) % 16]


def dew_point_c(temp_c: float | None, humidity: float | None) -> float | None:
    """Magnus-Tetens. Used only when a provider omits dew point."""
    if temp_c is None or humidity is None or humidity <= 0:
        return None
    import math
    a, b = 17.27, 237.7
    gamma = (a * temp_c) / (b + temp_c) + math.log(humidity / 100.0)
    return (b * gamma) / (a - gamma)


def heat_index_c(temp_c: float | None, humidity: float | None) -> float | None:
    """Rothfusz regression, valid roughly above 27 C. Returns temp when not applicable."""
    if temp_c is None or humidity is None:
        return None
    if temp_c < 26.7:
        return temp_c
    f = c_to_f(temp_c)
    hi = (-42.379 + 2.04901523 * f + 10.14333127 * humidity
          - 0.22475541 * f * humidity - 6.83783e-3 * f * f
          - 5.481717e-2 * humidity * humidity + 1.22874e-3 * f * f * humidity
          + 8.5282e-4 * f * humidity * humidity - 1.99e-6 * f * f * humidity * humidity)
    return f_to_c(hi)


def wind_chill_c(temp_c: float | None, wind_kmh: float | None) -> float | None:
    """Environment Canada / NWS formula, valid at or below 10 C and above 4.8 km/h."""
    if temp_c is None or wind_kmh is None:
        return None
    if temp_c > 10.0 or wind_kmh <= 4.8:
        return temp_c
    v = wind_kmh ** 0.16
    return 13.12 + 0.6215 * temp_c - 11.37 * v + 0.3965 * temp_c * v


def apparent_temperature_c(temp_c: float | None, humidity: float | None,
                           wind_kmh: float | None, solar_wm2: float | None = None) -> float | None:
    """Shade-free apparent temperature that blends wind chill and heat index.

    Cold side uses wind chill, hot side uses heat index, and the muggy middle ground
    falls back to the Steadman formula; a small solar bonus is applied when a
    shortwave radiation figure is available (Steadman 1994 does the same).
    """
    if temp_c is None:
        return None
    if temp_c <= 10.0 and wind_kmh is not None:
        return wind_chill_c(temp_c, wind_kmh)
    if temp_c >= 26.7 and humidity is not None:
        return heat_index_c(temp_c, humidity)
    import math
    if humidity is None or wind_kmh is None:
        return temp_c
    e = (humidity / 100.0) * 6.105 * math.exp(17.27 * temp_c / (237.7 + temp_c))  # vapour pressure hPa
    at = temp_c + 0.33 * e - 0.70 * (wind_kmh / 3.6) - 4.0
    if solar_wm2:
        at += 0.01 * solar_wm2
    return at


def uv_index_category(uv: float | None) -> str | None:
    if uv is None:
        return None
    if uv < 3:
        return "low"
    if uv < 6:
        return "moderate"
    if uv < 8:
        return "high"
    if uv < 11:
        return "very_high"
    return "extreme"


def cdd_hdd(temp_c: float | None) -> tuple[float | None, float | None]:
    """Degree-days against the 18.3 C (65 F) balance point used by utilities."""
    if temp_c is None:
        return None, None
    base = 18.3
    return (max(0.0, temp_c - base), max(0.0, base - temp_c))
