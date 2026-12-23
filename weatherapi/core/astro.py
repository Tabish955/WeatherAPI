"""Offline astronomy: sun, twilight, golden hour, moon phase and moon rise/set.

Timeanddate-class sites are mostly a solvers wrapped in HTML. We do the solving
locally instead: NOAA's solar position algorithm (accurate to about a minute for
sunrise/sunset) and Meeus' truncated lunar ephemeris (accurate to about a tenth of a
degree, i.e. a few minutes on moonrise). That means the astronomy surfaces of this API
work with zero upstream calls, zero scraping and zero keys -- and stay correct when
timeanddate.com changes its markup.

Everything here is pure: give it a date, a latitude, a longitude and a zone.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date as Date
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

RAD = math.pi / 180.0
DEG = 180.0 / math.pi

# Standard refraction-corrected altitudes (degrees above the horizon).
SUNRISE_ALT = -0.833    # refraction + solar semi-diameter
CIVIL_ALT = -6.0
NAUTICAL_ALT = -12.0
ASTRONOMICAL_ALT = -18.0
GOLDEN_ALT = 6.0        # end of golden hour (some conventions use 4 or 10)
BLUE_ALT = -4.0
MOONRISE_ALT = 0.125    # geometric altitude ignoring parallax/refraction


# --------------------------------------------------------------------------- time
def _julian_day(dt: datetime) -> float:
    """Julian day from an aware datetime (UTC)."""
    dt = dt.astimezone(timezone.utc)
    y, m = dt.year, dt.month
    d = (dt.day + dt.hour / 24 + dt.minute / 1440 + dt.second / 86400)
    if m <= 2:
        y -= 1
        m += 12
    a = y // 100
    b = 2 - a + a // 4
    return int(365.25 * (y + 4716)) + int(30.6001 * (m + 1)) + d + b - 1524.5


def _jd_from_midnight_utc(day: Date, minutes: float = 0.0) -> float:
    return _julian_day(datetime(day.year, day.month, day.day, tzinfo=timezone.utc)) + minutes / 1440.0


# ------------------------------------------------------------------- solar core
def _solar_terms(jd: float) -> tuple[float, float]:
    """Return (declination_deg, equation_of_time_minutes) for a Julian day. NOAA."""
    t = (jd - 2451545.0) / 36525.0
    l0 = (280.46646 + t * (36000.76983 + t * 0.0003032)) % 360.0
    m = 357.52911 + t * (35999.05029 - 0.0001537 * t)
    e = 0.016708634 - t * (0.000042037 + 0.0000001267 * t)
    m_rad = m * RAD
    c = (math.sin(m_rad) * (1.914602 - t * (0.004817 + 0.000014 * t))
         + math.sin(2 * m_rad) * (0.019993 - 0.000101 * t)
         + math.sin(3 * m_rad) * 0.000289)
    true_long = l0 + c
    omega = 125.04 - 1934.136 * t
    app_long = true_long - 0.00569 - 0.00478 * math.sin(omega * RAD)
    mean_obliq = (23 + (26 + (21.448 - t * (46.815 + t * (0.00059 - t * 0.001813))) / 60) / 60)
    obliq = mean_obliq + 0.00256 * math.cos(omega * RAD)
    decl = math.asin(math.sin(obliq * RAD) * math.sin(app_long * RAD)) * DEG
    y = math.tan(obliq * RAD / 2) ** 2
    eq = (y * math.sin(2 * l0 * RAD)
          - 2 * e * math.sin(m_rad)
          + 4 * e * y * math.sin(m_rad) * math.cos(2 * l0 * RAD)
          - 0.5 * y * y * math.sin(4 * l0 * RAD)
          - 1.25 * e * e * math.sin(2 * m_rad))
    return decl, 4 * eq * DEG


def _hour_angle(lat: float, decl: float, altitude: float) -> float | None:
    """Hour angle in degrees for a given solar altitude, or None if never reached."""
    cos_h = ((math.sin(altitude * RAD) - math.sin(lat * RAD) * math.sin(decl * RAD))
             / (math.cos(lat * RAD) * math.cos(decl * RAD)))
    if cos_h > 1.0 or cos_h < -1.0:
        return None
    return math.acos(cos_h) * DEG


def _event_time(day: Date, tz: ZoneInfo, minutes_utc: float) -> datetime:
    base = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
    return (base + timedelta(minutes=minutes_utc)).astimezone(tz)


def _solar_events(day: Date, lat: float, lon: float, tz: ZoneInfo, altitude: float,
                  rising: bool) -> datetime | None:
    """Solve for a solar altitude crossing on `day`, iterating twice for accuracy."""
    minutes = 720.0                          # seed with local solar noon
    for _ in range(2):
        decl, eqtime = _solar_terms(_jd_from_midnight_utc(day, minutes))
        noon = 720.0 - 4.0 * lon - eqtime    # minutes UTC
        ha = _hour_angle(lat, decl, altitude)
        if ha is None:
            return None
        minutes = noon - 4.0 * ha if rising else noon + 4.0 * ha
        if not (-1440 < minutes < 2880):
            return None
    return _event_time(day, tz, minutes)


def solar_noon(day: Date, lon: float, tz: ZoneInfo) -> datetime:
    _, eqtime = _solar_terms(_jd_from_midnight_utc(day, 720))
    return _event_time(day, tz, 720.0 - 4.0 * lon - eqtime)


def solar_position_alt_az(when: datetime, lat: float, lon: float) -> tuple[float, float]:
    """Instantaneous solar altitude and azimuth (degrees) -- used for golden-hour maths.

    Azimuth is measured clockwise from true north (the convention every weather UI uses).
    """
    decl, eqtime = _solar_terms(_julian_day(when))
    utc = when.astimezone(timezone.utc)
    minutes = utc.hour * 60 + utc.minute + utc.second / 60.0
    true_solar = minutes + eqtime + 4.0 * lon          # minutes past UTC midnight
    ha = (true_solar / 4.0 - 180.0)                    # hour angle, degrees
    lat_r, decl_r, ha_r = lat * RAD, decl * RAD, ha * RAD

    sin_alt = (math.sin(lat_r) * math.sin(decl_r)
               + math.cos(lat_r) * math.cos(decl_r) * math.cos(ha_r))
    alt = math.asin(max(-1.0, min(1.0, sin_alt)))
    cos_alt = math.cos(alt)
    if abs(cos_alt) < 1e-9:                            # sun straight overhead
        return alt * DEG, 0.0
    sin_az = -math.sin(ha_r) * math.cos(decl_r) / cos_alt
    cos_az = (math.sin(decl_r) - math.sin(lat_r) * sin_alt) / (math.cos(lat_r) * cos_alt)
    az = math.atan2(max(-1.0, min(1.0, sin_az)), max(-1.0, min(1.0, cos_az))) * DEG
    return alt * DEG, az % 360.0


# -------------------------------------------------------------------- lunar core
_MOON_LR: tuple[tuple[int, int, int, int, float, float], ...] = (
    # (D, M, M', F, coefficient of longitude in 1e-6 deg, coefficient of distance in 1e-3 km)
    (0, 0, 1, 0, 6288774, -20905355),
    (2, 0, -1, 0, 1274027, -3699111),
    (2, 0, 0, 0, 658314, -2955968),
    (0, 0, 2, 0, 213618, -569925),
    (0, 1, 0, 0, -185116, 48888),
    (0, 0, 0, 2, -114332, -3149),
    (2, 0, -2, 0, 58793, 246158),
    (2, -1, -1, 0, 57066, -152138),
    (2, 0, 1, 0, 53322, -170733),
    (2, -1, 0, 0, 45758, -204586),
    (0, 1, -1, 0, -40923, -129620),
    (1, 0, 0, 0, -34720, 108743),
    (0, 1, 1, 0, -30383, 104755),
    (2, 0, 0, -2, 15327, 10321),
    (0, 0, 1, 2, -12528, 0),
    (0, 0, 1, -2, 10980, 79661),
    (4, 0, -1, 0, 10675, -34782),
    (0, 0, 3, 0, 10034, -23210),
    (4, 0, -2, 0, 8548, -21636),
)
_MOON_B: tuple[tuple[int, int, int, int, float], ...] = (
    (0, 0, 0, 1, 5128122),
    (0, 0, 1, 1, 280602),
    (0, 0, 1, -1, 277693),
    (2, 0, 0, -1, 173237),
    (2, 0, -1, 1, 55413),
    (2, 0, -1, -1, 46271),
    (2, 0, 0, 1, 32573),
    (0, 0, 2, 1, 17198),
    (2, 0, 1, -1, 9266),
    (0, 0, 2, -1, 8822),
    (2, -1, 0, -1, 8216),
    (2, 0, -2, -1, 4324),
    (2, 0, 1, 1, 4200),
    (2, 1, 0, -1, -3359),
    (2, -1, -1, 1, 2463),
)


@dataclass(frozen=True)
class MoonState:
    ecliptic_lon: float
    ecliptic_lat: float
    distance_km: float
    ra: float
    dec: float


def moon_state(when: datetime) -> MoonState:
    """Meeus chapter 47, low precision: ~10 arcseconds in longitude."""
    t = (_julian_day(when) - 2451545.0) / 36525.0
    lp = (218.3164477 + 481267.88123421 * t - 0.0015786 * t ** 2
          + t ** 3 / 538841 - t ** 4 / 65194000)
    d = (297.8501921 + 445267.1114034 * t - 0.0018819 * t ** 2
         + t ** 3 / 545868 - t ** 4 / 113065000)
    m = 357.5291092 + 35999.0502909 * t - 0.0001536 * t ** 2 + t ** 3 / 24490000
    mp = (134.9633964 + 477198.8675055 * t + 0.0087414 * t ** 2
          + t ** 3 / 69699 - t ** 4 / 14712000)
    f = (93.2720950 + 483202.0175233 * t - 0.0036539 * t ** 2
         - t ** 3 / 3526000 + t ** 4 / 863310000)
    a1 = 119.75 + 131.849 * t
    a2 = 53.09 + 479264.290 * t
    a3 = 313.45 + 481266.484 * t
    e = 1 - 0.002516 * t - 0.0000074 * t ** 2

    lon_sum = 0.0
    dist_sum = 0.0
    for cd, cm, cmp, cf, cl, cdist in _MOON_LR:
        arg = (cd * d + cm * m + cmp * mp + cf * f) * RAD
        factor = e ** abs(cm)
        lon_sum += cl * factor * math.sin(arg)
        dist_sum += cdist * factor * math.cos(arg)

    lat_sum = 0.0
    for cd, cm, cmp, cf, cb in _MOON_B:
        arg = (cd * d + cm * m + cmp * mp + cf * f) * RAD
        lat_sum += cb * (e ** abs(cm)) * math.sin(arg)

    lon_sum += (3958 * math.sin(a1 * RAD) + 1962 * math.sin((lp - f) * RAD)
                + 318 * math.sin(a2 * RAD))
    lat_sum += (-2235 * math.sin(lp * RAD) + 382 * math.sin(a3 * RAD)
                + 175 * math.sin((a1 - f) * RAD) + 175 * math.sin((a1 + f) * RAD)
                + 127 * math.sin((lp - mp) * RAD) - 115 * math.sin((lp + mp) * RAD))

    lon = (lp + lon_sum / 1e6) % 360.0
    lat = lat_sum / 1e6
    dist = 385000.56 + dist_sum / 1000.0

    # Ecliptic -> equatorial.
    t_obliq = 23.439291 - 0.0130042 * t
    lon_r, lat_r, obl_r = lon * RAD, lat * RAD, t_obliq * RAD
    ra = math.atan2(math.sin(lon_r) * math.cos(obl_r) - math.tan(lat_r) * math.sin(obl_r),
                    math.cos(lon_r))
    dec = math.asin(math.sin(lat_r) * math.cos(obl_r)
                    + math.cos(lat_r) * math.sin(obl_r) * math.sin(lon_r))
    return MoonState(lon, lat, dist, (ra * DEG) % 360.0, dec * DEG)


def _gmst_deg(when: datetime) -> float:
    jd = _julian_day(when)
    t = (jd - 2451545.0) / 36525.0
    return (280.46061837 + 360.98564736629 * (jd - 2451545.0)
            + 0.000387933 * t ** 2 - t ** 3 / 38710000) % 360.0


def moon_altitude(when: datetime, lat: float, lon: float) -> float:
    st = moon_state(when)
    ha = (_gmst_deg(when) + lon - st.ra) % 360.0
    lat_r, dec_r, ha_r = lat * RAD, st.dec * RAD, ha * RAD
    alt = math.asin(math.sin(lat_r) * math.sin(dec_r)
                    + math.cos(lat_r) * math.cos(dec_r) * math.cos(ha_r)) * DEG
    # Topocentric parallax correction: the Moon is close enough that it matters.
    alt -= 0.0174 * math.cos(alt * RAD) * (6378.14 / st.distance_km) * DEG * 60 / 60
    return alt


def moon_phase(when: datetime) -> tuple[float, float, str]:
    """Return (illumination 0-1, phase angle 0-360, phase name).

    Phase angle is the Moon's ecliptic elongation from the Sun: 0 = new, 90 = first
    quarter, 180 = full, 270 = last quarter.
    """
    jd = _julian_day(when)
    decl, eqtime = _solar_terms(jd)  # noqa: F841 - keeps the call site symmetrical
    t = (jd - 2451545.0) / 36525.0
    sun_lon = (280.46646 + t * (36000.76983 + t * 0.0003032) + 0.0000) % 360.0
    sun_lon += (1.914602 - 0.004817 * t) * math.sin((357.52911 + 35999.05029 * t) * RAD)
    elong = (moon_state(when).ecliptic_lon - sun_lon) % 360.0
    illumination = 0.5 * (1 - math.cos(elong * RAD))
    if elong < 22.5 or elong >= 337.5:
        name = "new"
    elif elong < 67.5:
        name = "waxing_crescent"
    elif elong < 112.5:
        name = "first_quarter"
    elif elong < 157.5:
        name = "waxing_gibbous"
    elif elong < 202.5:
        name = "full"
    elif elong < 247.5:
        name = "waning_gibbous"
    elif elong < 292.5:
        name = "last_quarter"
    else:
        name = "waning_crescent"
    return illumination, elong, name


def _moon_crossing(day: Date, lat: float, lon: float, tz: ZoneInfo, rising: bool) -> datetime | None:
    """Scan the local day in 10-minute steps and bisect the altitude crossing."""
    start = datetime(day.year, day.month, day.day, tzinfo=tz).astimezone(timezone.utc)
    step = timedelta(minutes=10)
    prev_t = start
    prev = moon_altitude(prev_t, lat, lon) - MOONRISE_ALT
    for i in range(1, 145):  # 24 hours at 10-minute resolution
        cur_t = start + step * i
        cur = moon_altitude(cur_t, lat, lon) - MOONRISE_ALT
        crossed = (prev < 0 <= cur) if rising else (prev >= 0 > cur)
        if crossed:
            lo, hi = prev_t, cur_t
            for _ in range(20):
                mid = lo + (hi - lo) / 2
                val = moon_altitude(mid, lat, lon) - MOONRISE_ALT
                if (val < 0) == (prev < 0):
                    lo = mid
                else:
                    hi = mid
            return (lo + (hi - lo) / 2).astimezone(tz)
        prev_t, prev = cur_t, cur
    return None


# ------------------------------------------------------------------------- public
@dataclass
class AstroDay:
    """One local day of astronomy. Times are None when the event does not occur
    (polar day/night, or a moon that rises and sets outside the local day)."""

    date: Date
    timezone: str
    sunrise: datetime | None = None
    sunset: datetime | None = None
    solar_noon: datetime | None = None
    day_length_seconds: int | None = None
    civil_twilight_begin: datetime | None = None
    civil_twilight_end: datetime | None = None
    nautical_twilight_begin: datetime | None = None
    nautical_twilight_end: datetime | None = None
    astronomical_twilight_begin: datetime | None = None
    astronomical_twilight_end: datetime | None = None
    golden_hour_morning_end: datetime | None = None
    golden_hour_evening_start: datetime | None = None
    blue_hour_morning: tuple[datetime, datetime] | None = None
    blue_hour_evening: tuple[datetime, datetime] | None = None
    max_solar_altitude: float | None = None
    moonrise: datetime | None = None
    moonset: datetime | None = None
    moon_illumination: float | None = None
    moon_phase_angle: float | None = None
    moon_phase_name: str | None = None
    polar_day: bool = False
    polar_night: bool = False
    notes: list[str] = field(default_factory=list)


def _safe(fn, *args):
    try:
        return fn(*args)
    except Exception:  # noqa: BLE001 - astronomy must never break an API response
        return None


def compute_astro(day: Date, lat: float, lon: float, tz: ZoneInfo) -> AstroDay:
    sunrise = _safe(_solar_events, day, lat, lon, tz, SUNRISE_ALT, True)
    sunset = _safe(_solar_events, day, lat, lon, tz, SUNRISE_ALT, False)
    polar_day = sunrise is None and sunset is None and abs(lat) > 60
    polar_night = False
    if polar_day:
        # Distinguish midnight sun from polar night by checking the noon altitude.
        alt, _ = solar_position_alt_az(solar_noon(day, lon, tz), lat, lon)
        polar_night = alt < 0
        polar_day = alt > 0

    length = None
    if sunrise and sunset:
        length = int((sunset - sunrise).total_seconds())

    noon = solar_noon(day, lon, tz)
    max_alt = None
    if noon is not None:
        max_alt = round(solar_position_alt_az(noon, lat, lon)[0], 2)

    illum = elong = pname = None
    try:
        illum, elong, pname = moon_phase(noon or datetime(day.year, day.month, day.day, 12,
                                                          tzinfo=timezone.utc))
        illum, elong = round(illum, 4), round(elong, 2)
    except Exception:  # noqa: BLE001
        pass

    return AstroDay(
        date=day,
        timezone=str(tz),
        sunrise=sunrise,
        sunset=sunset,
        solar_noon=noon,
        day_length_seconds=length,
        civil_twilight_begin=_safe(_solar_events, day, lat, lon, tz, CIVIL_ALT, True),
        civil_twilight_end=_safe(_solar_events, day, lat, lon, tz, CIVIL_ALT, False),
        nautical_twilight_begin=_safe(_solar_events, day, lat, lon, tz, NAUTICAL_ALT, True),
        nautical_twilight_end=_safe(_solar_events, day, lat, lon, tz, NAUTICAL_ALT, False),
        astronomical_twilight_begin=_safe(_solar_events, day, lat, lon, tz, ASTRONOMICAL_ALT, True),
        astronomical_twilight_end=_safe(_solar_events, day, lat, lon, tz, ASTRONOMICAL_ALT, False),
        golden_hour_morning_end=_safe(_solar_events, day, lat, lon, tz, GOLDEN_ALT, True),
        golden_hour_evening_start=_safe(_solar_events, day, lat, lon, tz, GOLDEN_ALT, False),
        blue_hour_morning=(_safe(_solar_events, day, lat, lon, tz, BLUE_ALT, True), sunrise)
        if sunrise else None,
        blue_hour_evening=(sunset, _safe(_solar_events, day, lat, lon, tz, BLUE_ALT, False))
        if sunset else None,
        max_solar_altitude=max_alt,
        moonrise=_safe(_moon_crossing, day, lat, lon, tz, True),
        moonset=_safe(_moon_crossing, day, lat, lon, tz, False),
        moon_illumination=illum,
        moon_phase_angle=elong,
        moon_phase_name=pname,
        polar_day=polar_day,
        polar_night=polar_night,
    )


def compute_astro_range(start: Date, days: int, lat: float, lon: float, tz: ZoneInfo) -> list[AstroDay]:
    return [compute_astro(start + timedelta(days=i), lat, lon, tz) for i in range(max(1, min(days, 16)))]


def resolve_tz(name: str | None, fallback_offset_hours: float | None = None) -> ZoneInfo:
    """Best-effort timezone resolution with a fixed-offset fallback."""
    if name:
        try:
            return ZoneInfo(name)
        except Exception:  # noqa: BLE001
            pass
    if fallback_offset_hours is not None:
        return ZoneInfo(f"Etc/GMT{'-' if fallback_offset_hours >= 0 else '+'}"
                        f"{int(abs(fallback_offset_hours))}")  # type: ignore[arg-type]
    return ZoneInfo("UTC")


def is_daylight(when: datetime, lat: float, lon: float) -> bool:
    alt, _ = solar_position_alt_az(when, lat, lon)
    return alt > SUNRISE_ALT


__all__ = [
    "AstroDay", "compute_astro", "compute_astro_range", "is_daylight",
    "moon_phase", "moon_state", "moon_altitude", "resolve_tz",
    "solar_position_alt_az", "solar_noon", "time",
]
