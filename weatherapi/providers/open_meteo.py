"""Open-Meteo -- the keyless backbone.

Open-Meteo stitches together dozens of national weather models (ECMWF, ICON, GFS,
GEM, UKMO, ARPEGE, JMA, CMA, Knmi Harmonie...) behind one clean, free, key-free JSON
surface. It is the only provider in this catalogue that needs no identifier of any
kind, which makes it the natural floor: if every other source is down or has changed
its markup, the API still answers.

Endpoint evidence: `docs/ENDPOINTS.md#open-meteo` (public, documented API).
"""

from __future__ import annotations

from datetime import date as Date
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from ..core.astro import is_daylight
from ..core.codes import Condition, from_wmo
from ..core.models import AirQuality, Current, Day, GeoPoint, Hour, Marine
from ..core.units import beaufort, dew_point_c, wind_direction_compass
from .base import Meta, Provider, ProviderPayload, Section

BASE = "https://api.open-meteo.com/v1/forecast"
AIR = "https://air-quality-api.open-meteo.com/v1/air-quality"
MARINE = "https://marine-api.open-meteo.com/v1/marine"
GEOCODE = "https://geocoding-api.open-meteo.com/v1/search"

CURRENT_FIELDS = (
    "temperature_2m,relative_humidity_2m,apparent_temperature,is_day,precipitation,"
    "rain,showers,snowfall,weather_code,cloud_cover,pressure_msl,wind_speed_10m,"
    "wind_direction_10m,wind_gusts_10m"
)
HOURLY_FIELDS = (
    "temperature_2m,relative_humidity_2m,dew_point_2m,apparent_temperature,"
    "precipitation_probability,precipitation,rain,showers,snowfall,snow_depth,"
    "weather_code,pressure_msl,cloud_cover,visibility,wind_speed_10m,"
    "wind_direction_10m,wind_gusts_10m,uv_index,is_day"
)
DAILY_FIELDS = (
    "weather_code,temperature_2m_max,temperature_2m_min,apparent_temperature_max,"
    "apparent_temperature_min,sunrise,sunset,daylight_duration,uv_index_max,"
    "precipitation_sum,rain_sum,showers_sum,snowfall_sum,precipitation_hours,"
    "precipitation_probability_max,wind_speed_10m_max,wind_gusts_10m_max,"
    "wind_direction_10m_dominant"
)


def _f(value: Any) -> float | None:
    """Coerce to float, mapping Open-Meteo's nulls to None."""
    if value is None:
        return None
    try:
        return round(float(value), 3)
    except (TypeError, ValueError):
        return None


def _dt(text: str | None, tz: ZoneInfo) -> datetime | None:
    if not text:
        return None
    try:
        return datetime.fromisoformat(text).replace(tzinfo=tz)
    except ValueError:
        return None


class OpenMeteo(Provider):
    meta = Meta(
        id="open_meteo",
        name="Open-Meteo",
        site="https://open-meteo.com/",
        docs="https://open-meteo.com/en/docs",
        attribution="Weather data by Open-Meteo.com (CC BY 4.0)",
        license="CC BY 4.0",
        auth="none",
        capabilities=(Section.CURRENT, Section.HOURLY, Section.DAILY, Section.AIR,
                      Section.MARINE, Section.GEOCODE),
        weight=1.0,
        rate_limit="600 calls/minute (fair use)",
        status="stable",
        evidence="observed",
        notes="Model blend; global 1-11 km. No key, no quota beyond fair use.",
    )

    async def geocode(self, query: str, limit: int = 8) -> list[GeoPoint]:
        res = await self.client.get(
            "open_meteo", GEOCODE,
            params={"name": query, "count": limit, "language": "en", "format": "json"},
            ttl_s=self.settings.ttl_geocode_s, fixture="geocode",
        )
        out: list[GeoPoint] = []
        for row in (res.json().get("results") or []):
            out.append(GeoPoint(
                name=row.get("name") or query,
                admin1=row.get("admin1"), admin2=row.get("admin2"),
                country=row.get("country"), country_code=row.get("country_code"),
                lat=float(row["latitude"]), lon=float(row["longitude"]),
                elevation_m=_f(row.get("elevation")), timezone=row.get("timezone"),
                population=row.get("population"),
                ids={"open_meteo": str(row.get("id"))},
                geocode_source="open_meteo",
            ))
        return out

    async def fetch(self, loc: GeoPoint, want: set[str], *, hours: int,
                    days: int) -> ProviderPayload:
        payload = self.payload()
        days = max(1, min(days, 16))
        tz = ZoneInfo(loc.timezone) if loc.timezone else ZoneInfo("UTC")
        forecast_days = max(days, 2)

        if want & {Section.CURRENT, Section.HOURLY, Section.DAILY, Section.ASTRO}:
            res = await self.client.get(
                "open_meteo", BASE,
                params={
                    "latitude": round(loc.lat, 4), "longitude": round(loc.lon, 4),
                    "timezone": "auto", "forecast_days": forecast_days,
                    "current": CURRENT_FIELDS, "hourly": HOURLY_FIELDS, "daily": DAILY_FIELDS,
                    "wind_speed_unit": "kmh", "temperature_unit": "celsius",
                    "precipitation_unit": "mm",
                },
                ttl_s=self.settings.ttl_hourly_s, fixture="forecast",
            )
            data = res.json()
            payload.raw_url = str(res.url)
            payload.cached = res.cached
            payload.fixture = res.fixture
            payload.latency_ms = res.elapsed_ms
            tzname = data.get("timezone") or loc.timezone
            if tzname:
                try:
                    tz = ZoneInfo(tzname)
                except Exception:  # noqa: BLE001
                    pass
            if Section.CURRENT in want:
                payload.current = self._current(data, tz, loc)
                payload.sections.add(Section.CURRENT)
            if Section.HOURLY in want:
                payload.hourly = self._hourly(data, tz, loc, hours)
                payload.sections.add(Section.HOURLY)
            if Section.DAILY in want:
                payload.daily = self._daily(data, tz, days)
                payload.sections.add(Section.DAILY)

        if Section.AIR in want:
            try:
                air = await self.client.get(
                    "open_meteo", AIR,
                    params={
                        "latitude": round(loc.lat, 4), "longitude": round(loc.lon, 4),
                        "timezone": "auto",
                        "current": ("european_aqi,us_aqi,pm10,pm2_5,carbon_monoxide,"
                                    "nitrogen_dioxide,sulphur_dioxide,ozone,alder_pollen,"
                                    "birch_pollen,grass_pollen,mugwort_pollen,olive_pollen,"
                                    "ragweed_pollen"),
                    },
                    ttl_s=self.settings.ttl_current_s, fixture="air",
                )
                payload.air_quality = self._air(air.json(), tz)
                payload.sections.add(Section.AIR)
            except Exception as exc:  # noqa: BLE001 - air quality is a bonus section
                payload.warnings.append(f"air quality unavailable: {exc}")

        if Section.MARINE in want:
            try:
                sea = await self.client.get(
                    "open_meteo", MARINE,
                    params={"latitude": round(loc.lat, 4), "longitude": round(loc.lon, 4),
                            "timezone": "auto",
                            "current": "wave_height,wave_direction,wave_period,sea_surface_temperature"},
                    ttl_s=self.settings.ttl_hourly_s, fixture="marine",
                )
                payload.marine = self._marine(sea.json(), tz)
                payload.sections.add(Section.MARINE)
            except Exception as exc:  # noqa: BLE001 - landlocked places simply have no sea
                payload.warnings.append(f"marine unavailable: {exc}")

        return payload

    # --- section parsers ---------------------------------------------------
    def _current(self, data: dict, tz: ZoneInfo, loc: GeoPoint) -> Current | None:
        cur = data.get("current") or {}
        if not cur:
            return None
        code = cur.get("weather_code")
        temp = _f(cur.get("temperature_2m"))
        humidity = _f(cur.get("relative_humidity_2m"))
        wind = _f(cur.get("wind_speed_10m"))
        when = _dt(cur.get("time"), tz)
        is_day = bool(cur.get("is_day")) if cur.get("is_day") is not None else (
            is_daylight(when, loc.lat, loc.lon) if when else None)
        return Current(
            time=when, temp_c=temp,
            feels_like_c=_f(cur.get("apparent_temperature")),
            dew_point_c=dew_point_c(temp, humidity),
            humidity_pct=humidity,
            pressure_hpa=_f(cur.get("pressure_msl")),
            wind_kph=wind,
            wind_gust_kph=_f(cur.get("wind_gusts_10m")),
            wind_dir_deg=_f(cur.get("wind_direction_10m")),
            wind_dir_cardinal=wind_direction_compass(_f(cur.get("wind_direction_10m"))),
            wind_beaufort=beaufort(wind),
            cloud_cover_pct=_f(cur.get("cloud_cover")),
            precip_mm=_f(cur.get("precipitation")),
            snow_mm=(_f(cur.get("snowfall")) or 0) * 10 if cur.get("snowfall") is not None else None,
            condition=self.cond(from_wmo(code), raw=code, system="wmo"),
            is_day=is_day,
            wind_chill_c=None,
        )

    def _hourly(self, data: dict, tz: ZoneInfo, loc: GeoPoint, hours: int) -> list[Hour]:
        block = data.get("hourly") or {}
        times = block.get("time") or []
        out: list[Hour] = []
        now = datetime.now(tz) - timedelta(hours=1)
        for i, stamp in enumerate(times):
            when = _dt(stamp, tz)
            if when is None or when < now:
                continue
            def at(name: str) -> float | None:
                series = block.get(name) or []
                return _f(series[i]) if i < len(series) else None
            temp = at("temperature_2m")
            humidity = at("relative_humidity_2m")
            wind = at("wind_speed_10m")
            code = at("weather_code")
            out.append(Hour(
                time=when, temp_c=temp, feels_like_c=at("apparent_temperature"),
                dew_point_c=at("dew_point_2m") if at("dew_point_2m") is not None
                else dew_point_c(temp, humidity),
                humidity_pct=humidity, pressure_hpa=at("pressure_msl"),
                wind_kph=wind, wind_gust_kph=at("wind_gusts_10m"),
                wind_dir_deg=at("wind_direction_10m"), cloud_cover_pct=at("cloud_cover"),
                visibility_km=(at("visibility") or 0) / 1000 if at("visibility") is not None else None,
                uv_index=at("uv_index"), precip_mm=at("precipitation"),
                precip_prob_pct=at("precipitation_probability"),
                snow_mm=(at("snowfall") or 0) * 10 if at("snowfall") is not None else None,
                condition=self.cond(from_wmo(int(code)) if code is not None else Condition.UNKNOWN,
                                    raw=code, system="wmo"),
                is_day=bool(at("is_day")) if at("is_day") is not None
                else is_daylight(when, loc.lat, loc.lon),
            ))
            if len(out) >= hours:
                break
        return out

    def _daily(self, data: dict, tz: ZoneInfo, days: int) -> list[Day]:
        block = data.get("daily") or {}
        times = block.get("time") or []
        out: list[Day] = []
        for i, stamp in enumerate(times[:days]):
            def at(name: str) -> float | None:
                series = block.get(name) or []
                return _f(series[i]) if i < len(series) else None

            def at_time(name: str) -> datetime | None:
                series = block.get(name) or []
                return _dt(series[i], tz) if i < len(series) else None

            code = at("weather_code")
            out.append(Day(
                date=Date.fromisoformat(stamp),
                temp_max_c=at("temperature_2m_max"), temp_min_c=at("temperature_2m_min"),
                feels_like_max_c=at("apparent_temperature_max"),
                feels_like_min_c=at("apparent_temperature_min"),
                condition=self.cond(from_wmo(int(code)) if code is not None else Condition.UNKNOWN,
                                    raw=code, system="wmo"),
                sunrise=at_time("sunrise"), sunset=at_time("sunset"),
                day_length_seconds=int(at("daylight_duration")) if at("daylight_duration") is not None else None,
                precip_mm=at("precipitation_sum"), rain_mm=at("rain_sum"),
                # Open-Meteo reports snowfall in centimetres; canonical is millimetres.
                snow_mm=(at("snowfall_sum") or 0) * 10 if at("snowfall_sum") is not None else None,
                precip_prob_pct=at("precipitation_probability_max"),
                precip_hours=at("precipitation_hours"),
                wind_max_kph=at("wind_speed_10m_max"),
                wind_gust_kph=at("wind_gusts_10m_max"),
                wind_dir_deg=at("wind_direction_10m_dominant"),
                uv_index_max=at("uv_index_max"),
            ))
        return out

    def _air(self, data: dict, tz: ZoneInfo) -> AirQuality:
        cur = data.get("current") or {}
        return AirQuality(
            time=_dt(cur.get("time"), tz),
            aqi_us=_f(cur.get("us_aqi")), aqi_eu=_f(cur.get("european_aqi")),
            pm2_5_ugm3=_f(cur.get("pm2_5")), pm10_ugm3=_f(cur.get("pm10")),
            o3_ugm3=_f(cur.get("ozone")), no2_ugm3=_f(cur.get("nitrogen_dioxide")),
            so2_ugm3=_f(cur.get("sulphur_dioxide")), co_ugm3=_f(cur.get("carbon_monoxide")),
            pollen_alder=_f(cur.get("alder_pollen")), pollen_birch=_f(cur.get("birch_pollen")),
            pollen_grass=_f(cur.get("grass_pollen")), pollen_mugwort=_f(cur.get("mugwort_pollen")),
            pollen_olive=_f(cur.get("olive_pollen")), pollen_ragweed=_f(cur.get("ragweed_pollen")),
            aqi_category=_aqi_category(_f(cur.get("us_aqi"))),
        )

    def _marine(self, data: dict, tz: ZoneInfo) -> Marine:
        cur = data.get("current") or {}
        return Marine(
            time=_dt(cur.get("time"), tz),
            wave_height_m=_f(cur.get("wave_height")),
            wave_period_s=_f(cur.get("wave_period")),
            wave_direction_deg=_f(cur.get("wave_direction")),
            water_temp_c=_f(cur.get("sea_surface_temperature")),
        )


def _aqi_category(us_aqi: float | None) -> str | None:
    if us_aqi is None:
        return None
    for limit, name in ((50, "good"), (100, "moderate"), (150, "unhealthy_sensitive"),
                        (200, "unhealthy"), (300, "very_unhealthy")):
        if us_aqi <= limit:
            return name
    return "hazardous"


__all__ = ["OpenMeteo", "BASE"]
