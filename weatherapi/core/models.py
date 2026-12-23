"""The canonical model.

Everything crossing a provider boundary is converted into these types before it is
allowed to touch the aggregator. Field names carry canonical units (``_c`` Celsius,
``_kph`` km/h, ``_hpa`` hectopascal, ``_mm`` millimetre, ``_km`` kilometre,
``_pct`` 0-100, ``_deg`` meteorological degrees clockwise from north) so a merge can
never silently mix Fahrenheit with Celsius, or inches with millimetres.
"""

from __future__ import annotations

from datetime import date as Date
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from .codes import Condition


class Model(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)


class GeoPoint(Model):
    """A resolved place. `ids` carries each provider's own identifier for it."""

    name: str
    admin1: str | None = None          # state / region / province
    admin2: str | None = None
    country: str | None = None
    country_code: str | None = None
    lat: float
    lon: float
    elevation_m: float | None = None
    timezone: str | None = None
    population: int | None = None
    ids: dict[str, str] = Field(default_factory=dict)   # {"accuweather": "328328", ...}
    geocode_source: str | None = None

    @property
    def label(self) -> str:
        parts = [self.name]
        if self.admin1 and self.admin1 != self.name:
            parts.append(self.admin1)
        if self.country:
            parts.append(self.country)
        return ", ".join(parts)


class ConditionInfo(Model):
    code: Condition = Condition.UNKNOWN
    label: str = "Unknown"
    icon: str = "unknown"
    group: str = "unknown"
    severity: int = 0
    raw: Any = None                    # the publisher's own value, kept for auditing
    raw_system: str | None = None      # "wmo" | "weather_com" | "metoffice" | ...

    @classmethod
    def make(cls, code: Condition, raw: Any = None, system: str | None = None) -> "ConditionInfo":
        info = code.info
        return cls(code=code, label=info.label, icon=info.icon, group=info.group,
                   severity=code.severity, raw=raw, raw_system=system)


class Current(Model):
    time: datetime | None = None
    temp_c: float | None = None
    feels_like_c: float | None = None
    dew_point_c: float | None = None
    humidity_pct: float | None = None
    pressure_hpa: float | None = None
    pressure_trend: str | None = None
    wind_kph: float | None = None
    wind_gust_kph: float | None = None
    wind_dir_deg: float | None = None
    wind_dir_cardinal: str | None = None
    wind_beaufort: int | None = None
    cloud_cover_pct: float | None = None
    visibility_km: float | None = None
    uv_index: float | None = None
    precip_mm: float | None = None          # last hour (or stated accumulation window)
    precip_rate_mm_h: float | None = None
    snow_mm: float | None = None
    condition: ConditionInfo | None = None
    is_day: bool | None = None
    station: str | None = None              # e.g. a Weather Underground PWS id
    observation_age_min: float | None = None
    heat_index_c: float | None = None
    wind_chill_c: float | None = None


class Hour(Model):
    time: datetime
    temp_c: float | None = None
    feels_like_c: float | None = None
    dew_point_c: float | None = None
    humidity_pct: float | None = None
    pressure_hpa: float | None = None
    wind_kph: float | None = None
    wind_gust_kph: float | None = None
    wind_dir_deg: float | None = None
    cloud_cover_pct: float | None = None
    visibility_km: float | None = None
    uv_index: float | None = None
    precip_mm: float | None = None
    precip_prob_pct: float | None = None
    snow_mm: float | None = None
    thunder_prob_pct: float | None = None
    condition: ConditionInfo | None = None
    is_day: bool | None = None


class Day(Model):
    date: Date
    temp_max_c: float | None = None
    temp_min_c: float | None = None
    temp_avg_c: float | None = None
    feels_like_max_c: float | None = None
    feels_like_min_c: float | None = None
    condition: ConditionInfo | None = None
    condition_text: str | None = None

    # Astronomy: filled from the local solver, providers' values kept for comparison.
    sunrise: datetime | None = None
    sunset: datetime | None = None
    day_length_seconds: int | None = None
    moonrise: datetime | None = None
    moonset: datetime | None = None
    moon_phase_name: str | None = None
    moon_illumination: float | None = None

    precip_mm: float | None = None
    precip_prob_pct: float | None = None
    precip_hours: float | None = None
    rain_mm: float | None = None
    snow_mm: float | None = None
    snow_depth_cm: float | None = None
    wind_max_kph: float | None = None
    wind_gust_kph: float | None = None
    wind_dir_deg: float | None = None
    humidity_avg_pct: float | None = None
    humidity_min_pct: float | None = None
    humidity_max_pct: float | None = None
    pressure_hpa: float | None = None
    uv_index_max: float | None = None
    cloud_cover_pct: float | None = None
    visibility_km: float | None = None
    dew_point_c: float | None = None
    heat_index_max_c: float | None = None
    thunder_prob_pct: float | None = None


class Alert(Model):
    id: str
    title: str
    event: str | None = None
    severity: str | None = None        # minor | moderate | severe | extreme | unknown
    urgency: str | None = None
    certainty: str | None = None
    areas: list[str] = Field(default_factory=list)
    onset: datetime | None = None
    expires: datetime | None = None
    issued: datetime | None = None
    description: str | None = None
    instruction: str | None = None
    headline: str | None = None
    sender: str | None = None
    url: str | None = None
    source: str | None = None


class AirQuality(Model):
    time: datetime | None = None
    aqi_us: float | None = None
    aqi_eu: float | None = None
    aqi_uk: float | None = None
    aqi_category: str | None = None
    pm2_5_ugm3: float | None = None
    pm10_ugm3: float | None = None
    o3_ugm3: float | None = None
    no2_ugm3: float | None = None
    so2_ugm3: float | None = None
    co_ugm3: float | None = None
    pollen_grass: float | None = None
    pollen_birch: float | None = None
    pollen_olive: float | None = None
    pollen_ragweed: float | None = None
    pollen_mugwort: float | None = None
    pollen_alder: float | None = None


class Marine(Model):
    time: datetime | None = None
    wave_height_m: float | None = None
    wave_period_s: float | None = None
    wave_direction_deg: float | None = None
    swell_height_m: float | None = None
    water_temp_c: float | None = None
    current_velocity_kmh: float | None = None


class Astro(Model):
    date: Date
    timezone: str | None = None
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
    computed: bool = True              # False when copied from a provider


class ProviderRef(Model):
    id: str
    name: str
    url: str | None = None
    attribution: str | None = None
    license: str | None = None
    fetched_at: datetime | None = None
    latency_ms: float | None = None
    ok: bool = True
    error: str | None = None
    cached: bool = False
    fixture: bool = False
    sections: list[str] = Field(default_factory=list)


class FieldAgreement(Model):
    """How the providers compared on one headline field."""

    field: str
    value: float | None = None
    spread: float | None = None        # max - min across providers
    agreement: float | None = None     # 0-1, 1 = identical
    n: int = 0
    values: dict[str, float] = Field(default_factory=dict)


class Consensus(Model):
    providers_used: list[str] = Field(default_factory=list)
    providers_failed: list[str] = Field(default_factory=list)
    fields: list[FieldAgreement] = Field(default_factory=list)
    disagreements: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


class WeatherBundle(Model):
    """The response body of the whole engine."""

    location: GeoPoint
    generated_at: datetime
    canonical_units: str = "celsius|km/h|hPa|mm|km"
    current: Current | None = None
    hourly: list[Hour] = Field(default_factory=list)
    daily: list[Day] = Field(default_factory=list)
    astro: list[Astro] = Field(default_factory=list)
    air_quality: AirQuality | None = None
    marine: Marine | None = None
    alerts: list[Alert] = Field(default_factory=list)
    sources: list[ProviderRef] = Field(default_factory=list)
    consensus: Consensus | None = None
    raw_refs: dict[str, str] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)
