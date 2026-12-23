"""Edge rendering: canonical models -> the JSON a client actually consumes.

The engine stores Celsius/kilometres-per-hour/hectopascals. This module is the only
place those numbers are converted, and it names output fields without unit suffixes
while publishing a ``units`` block that says what the numbers mean. That is the
contract most weather APIs converge on, and it keeps a metric client from ever
receiving an imperial number by accident.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from .models import (AirQuality, Alert, Astro, ConditionInfo, Current, Day, GeoPoint,
                     Hour, Marine, ProviderRef, WeatherBundle)
from .units import (UnitSystem, beaufort, c_to_f, hpa_to, km_to, kmh_to, mm_to,
                    uv_index_category, wind_direction_compass, heat_index_c, wind_chill_c)


def _t(system: UnitSystem, value: float | None) -> float | None:
    if value is None:
        return None
    return round(c_to_f(value) if system.temperature == "F" else value, 1)


def _v(system: UnitSystem, value: float | None) -> float | None:
    converted = kmh_to(system, value)
    return None if converted is None else round(converted, 1)


def _p(system: UnitSystem, value: float | None) -> float | None:
    converted = hpa_to(system, value)
    return None if converted is None else round(converted, 1)


def _mm(system: UnitSystem, value: float | None) -> float | None:
    converted = mm_to(system, value)
    return None if converted is None else round(converted, 2)


def _dist(system: UnitSystem, value: float | None) -> float | None:
    converted = km_to(system, value)
    return None if converted is None else round(converted, 1)


def _snow(system: UnitSystem, millimetres: float | None) -> float | None:
    if millimetres is None:
        return None
    if system.snow_depth == "in":
        return round(millimetres / 25.4, 2)
    return round(millimetres / 10.0, 1)   # centimetres


def _pct(value: float | None) -> float | None:
    return None if value is None else round(value, 1)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _cond(condition: ConditionInfo | None) -> dict | None:
    if not condition:
        return None
    return {
        "code": condition.code.value,
        "label": condition.label,
        "icon": condition.icon,
        "group": condition.group,
        "severity": condition.severity,
        "raw": condition.raw,
        "raw_system": condition.raw_system,
    }


def _wind(system: UnitSystem, speed: float | None, gust: float | None,
          direction: float | None, cardinal: str | None = None) -> dict:
    return {
        "speed": _v(system, speed),
        "gust": _v(system, gust),
        "direction": direction,
        "compass": cardinal or wind_direction_compass(direction),
        "beaufort": beaufort(speed),
    }


def render_geo(loc: GeoPoint) -> dict:
    return {
        "name": loc.name, "label": loc.label,
        "admin1": loc.admin1, "admin2": loc.admin2,
        "country": loc.country, "country_code": loc.country_code,
        "latitude": loc.lat, "longitude": loc.lon,
        "elevation": loc.elevation_m, "timezone": loc.timezone,
        "population": loc.population,
        "provider_ids": loc.ids,
    }


def render_current(current: Current, system: UnitSystem) -> dict:
    return {
        "time": _iso(current.time),
        "temperature": _t(system, current.temp_c),
        "feels_like": _t(system, current.feels_like_c),
        "heat_index": _t(system, current.heat_index_c or heat_index_c(current.temp_c,
                                                                     current.humidity_pct)),
        "wind_chill": _t(system, current.wind_chill_c or wind_chill_c(current.temp_c,
                                                                     current.wind_kph)),
        "dew_point": _t(system, current.dew_point_c),
        "humidity": _pct(current.humidity_pct),
        "pressure": _p(system, current.pressure_hpa),
        "pressure_trend": current.pressure_trend,
        "wind": _wind(system, current.wind_kph, current.wind_gust_kph,
                      current.wind_dir_deg, current.wind_dir_cardinal),
        "cloud_cover": _pct(current.cloud_cover_pct),
        "visibility": _dist(system, current.visibility_km),
        "uv_index": current.uv_index,
        "uv_category": uv_index_category(current.uv_index),
        "precipitation": {
            "last_hour": _mm(system, current.precip_mm),
            "rate": _mm(system, current.precip_rate_mm_h),
            "snow": _snow(system, current.snow_mm),
        },
        "condition": _cond(current.condition),
        "is_day": current.is_day,
        "station": current.station,
    }


def render_hour(hour: Hour, system: UnitSystem) -> dict:
    return {
        "time": _iso(hour.time),
        "temperature": _t(system, hour.temp_c),
        "feels_like": _t(system, hour.feels_like_c),
        "dew_point": _t(system, hour.dew_point_c),
        "humidity": _pct(hour.humidity_pct),
        "pressure": _p(system, hour.pressure_hpa),
        "wind": _wind(system, hour.wind_kph, hour.wind_gust_kph, hour.wind_dir_deg),
        "cloud_cover": _pct(hour.cloud_cover_pct),
        "visibility": _dist(system, hour.visibility_km),
        "uv_index": hour.uv_index,
        "precipitation": {
            "amount": _mm(system, hour.precip_mm),
            "probability": hour.precip_prob_pct,
            "snow": _snow(system, hour.snow_mm),
            "thunder_probability": hour.thunder_prob_pct,
        },
        "condition": _cond(hour.condition),
        "is_day": hour.is_day,
    }


def render_day(day: Day, system: UnitSystem) -> dict:
    return {
        "date": day.date.isoformat(),
        "temperature": {
            "max": _t(system, day.temp_max_c),
            "min": _t(system, day.temp_min_c),
            "avg": _t(system, day.temp_avg_c),
            "feels_like_max": _t(system, day.feels_like_max_c),
            "feels_like_min": _t(system, day.feels_like_min_c),
            "heat_index_max": _t(system, day.heat_index_max_c),
        },
        "condition": _cond(day.condition),
        "condition_text": day.condition_text,
        "sun": {
            "sunrise": _iso(day.sunrise),
            "sunset": _iso(day.sunset),
            "day_length_seconds": day.day_length_seconds,
        },
        "moon": {
            "moonrise": _iso(day.moonrise),
            "moonset": _iso(day.moonset),
            "phase": day.moon_phase_name,
            "illumination": day.moon_illumination,
        },
        "precipitation": {
            "total": _mm(system, day.precip_mm),
            "rain": _mm(system, day.rain_mm),
            "snow": _snow(system, day.snow_mm),
            "probability": day.precip_prob_pct,
            "hours": day.precip_hours,
            "thunder_probability": day.thunder_prob_pct,
        },
        "wind": _wind(system, day.wind_max_kph, day.wind_gust_kph, day.wind_dir_deg),
        "humidity": {
            "avg": day.humidity_avg_pct, "min": day.humidity_min_pct,
            "max": day.humidity_max_pct,
        },
        "pressure": _p(system, day.pressure_hpa),
        "uv_index_max": day.uv_index_max,
        "uv_category": uv_index_category(day.uv_index_max),
        "cloud_cover": _pct(day.cloud_cover_pct),
        "visibility": _dist(system, day.visibility_km),
        "dew_point": _t(system, day.dew_point_c),
    }


def render_astro(astro: Astro, system: UnitSystem) -> dict:
    return {
        "date": astro.date.isoformat(),
        "timezone": astro.timezone,
        "sun": {
            "sunrise": _iso(astro.sunrise),
            "sunset": _iso(astro.sunset),
            "solar_noon": _iso(astro.solar_noon),
            "day_length_seconds": astro.day_length_seconds,
            "max_altitude": astro.max_solar_altitude,
            "polar_day": astro.polar_day,
            "polar_night": astro.polar_night,
            "golden_hour_morning_end": _iso(astro.golden_hour_morning_end),
            "golden_hour_evening_start": _iso(astro.golden_hour_evening_start),
            "blue_hour_morning": [_iso(astro.blue_hour_morning[0]), _iso(astro.blue_hour_morning[1])]
            if astro.blue_hour_morning else None,
            "blue_hour_evening": [_iso(astro.blue_hour_evening[0]), _iso(astro.blue_hour_evening[1])]
            if astro.blue_hour_evening else None,
        },
        "twilight": {
            "civil": {"begin": _iso(astro.civil_twilight_begin),
                      "end": _iso(astro.civil_twilight_end)},
            "nautical": {"begin": _iso(astro.nautical_twilight_begin),
                         "end": _iso(astro.nautical_twilight_end)},
            "astronomical": {"begin": _iso(astro.astronomical_twilight_begin),
                             "end": _iso(astro.astronomical_twilight_end)},
        },
        "moon": {
            "moonrise": _iso(astro.moonrise),
            "moonset": _iso(astro.moonset),
            "phase": astro.moon_phase_name,
            "phase_angle": astro.moon_phase_angle,
            "illumination": astro.moon_illumination,
        },
        "computed_locally": astro.computed,
    }


def render_air(air: AirQuality) -> dict:
    return {
        "time": _iso(air.time),
        "aqi": {"us": air.aqi_us, "eu": air.aqi_eu, "uk": air.aqi_uk,
                "category": air.aqi_category},
        "pollutants": {
            "pm2_5": air.pm2_5_ugm3, "pm10": air.pm10_ugm3, "ozone": air.o3_ugm3,
            "nitrogen_dioxide": air.no2_ugm3, "sulphur_dioxide": air.so2_ugm3,
            "carbon_monoxide": air.co_ugm3,
        },
        "pollen": {
            "grass": air.pollen_grass, "birch": air.pollen_birch, "olive": air.pollen_olive,
            "ragweed": air.pollen_ragweed, "mugwort": air.pollen_mugwort,
            "alder": air.pollen_alder,
        },
    }


def render_marine(marine: Marine, system: UnitSystem) -> dict:
    factor = 3.28084 if system.distance == "mi" else 1.0
    unit = "ft" if system.distance == "mi" else "m"
    return {
        "time": _iso(marine.time),
        "wave_height": None if marine.wave_height_m is None else round(marine.wave_height_m * factor, 2),
        "wave_height_unit": unit,
        "wave_period": marine.wave_period_s,
        "wave_direction": marine.wave_direction_deg,
        "swell_height": marine.swell_height_m,
        "water_temperature": _t(system, marine.water_temp_c),
    }


def render_alert(alert: Alert) -> dict:
    return {
        "id": alert.id, "title": alert.title, "event": alert.event,
        "severity": alert.severity, "urgency": alert.urgency, "certainty": alert.certainty,
        "areas": alert.areas,
        "onset": _iso(alert.onset), "expires": _iso(alert.expires), "issued": _iso(alert.issued),
        "headline": alert.headline, "description": alert.description,
        "instruction": alert.instruction, "sender": alert.sender,
        "url": alert.url, "source": alert.source,
    }


def render_source(ref: ProviderRef) -> dict:
    return {
        "id": ref.id, "name": ref.name, "url": ref.url, "attribution": ref.attribution,
        "license": ref.license, "ok": ref.ok, "error": ref.error,
        "latency_ms": None if ref.latency_ms is None else round(ref.latency_ms, 1),
        "cached": ref.cached, "fixture": ref.fixture, "sections": ref.sections,
        "fetched_at": _iso(ref.fetched_at),
    }


def render_bundle(bundle: WeatherBundle, system: UnitSystem,
                  sections: set[str] | None = None) -> dict[str, Any]:
    sections = sections or {"current", "hourly", "daily", "astro", "alerts", "air", "marine"}
    payload: dict[str, Any] = {
        "location": render_geo(bundle.location),
        "units": system.describe(),
        "generated_at": _iso(bundle.generated_at),
    }
    if "current" in sections and bundle.current:
        payload["current"] = render_current(bundle.current, system)
    if "hourly" in sections:
        payload["hourly"] = [render_hour(h, system) for h in bundle.hourly]
    if "daily" in sections:
        payload["daily"] = [render_day(d, system) for d in bundle.daily]
    if "astro" in sections and bundle.astro:
        payload["astro"] = [render_astro(a, system) for a in bundle.astro]
    if "alerts" in sections:
        payload["alerts"] = [render_alert(a) for a in bundle.alerts]
    if "air" in sections and bundle.air_quality:
        payload["air_quality"] = render_air(bundle.air_quality)
    if "marine" in sections and bundle.marine:
        payload["marine"] = render_marine(bundle.marine, system)
    payload["sources"] = [render_source(s) for s in bundle.sources]
    if bundle.consensus:
        payload["consensus"] = bundle.consensus.model_dump(mode="json")
    if bundle.raw_refs:
        payload["raw"] = bundle.raw_refs
    payload["warnings"] = bundle.warnings
    return payload


__all__ = ["render_bundle", "render_current", "render_day", "render_hour", "render_astro",
           "render_geo", "render_air", "render_alert", "render_source"]
