"""MSN Weather (msn.com) -- Microsoft's consumer weather surface.

The MSN weather page and the Windows weather widget share one public JSON endpoint
that needs no login and no user token, only the *publishable* application id that
ships in the widget's own client. It is unusually generous: a single ``overview``
call returns current conditions, hourly, 10-day, minute-level precipitation,
life indices, severe-weather notices and sun/moon data.

Shape (as observed across several independent clients):

    {"value": [{"responses": [{"weather": [{...}]}]}]}

with each ``weather[0]`` object holding ``current`` plus forecast containers. Because
this is an unofficial surface, the parser is alias-driven and never raises on a
missing key -- see :mod:`weatherapi.core.tolerant`. Anything it cannot understand is
simply not claimed.

Endpoint evidence: `docs/ENDPOINTS.md#msn-weather` (publishable key, observed in the
Windows widget and in multiple open-source clients).
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from ..core.codes import Condition, from_msn, from_text
from ..core.models import Alert, Astro, Current, Day, GeoPoint, Hour
from ..core.tolerant import deep_find, first_number, list_of_dicts, parse_dt, pick
from ..core.units import beaufort, dew_point_c, wind_direction_compass
from .base import Meta, Provider, ProviderPayload, Section

OVERVIEW = "https://api.msn.com/weather/overview"


class Msn(Provider):
    meta = Meta(
        id="msn",
        name="MSN Weather (msn.com)",
        site="https://www.msn.com/en-us/weather",
        docs="https://helpcenter.msn.com/kb/articles/115-weather-api-documentation",
        attribution="Weather data from Microsoft MSN Weather",
        license="Microsoft service terms; unofficial endpoint",
        auth="publishable_key",
        capabilities=(Section.CURRENT, Section.HOURLY, Section.DAILY, Section.ALERTS,
                      Section.ASTRO),
        weight=0.8,
        rate_limit="Unspecified; be conservative (1 call / 10 min per location)",
        status="experimental",
        evidence="observed",
        notes="One call returns current + hourly + daily + astronomy + notices.",
    )

    async def fetch(self, loc: GeoPoint, want: set[str], *, hours: int,
                    days: int) -> ProviderPayload:
        payload = self.payload()
        tz = ZoneInfo(loc.timezone) if loc.timezone else ZoneInfo("UTC")
        res = await self.client.get(
            "msn", OVERVIEW,
            params={
                "apikey": self.settings.msn_api_key,
                "ocid": "msftweather",
                "cm": "en-us",
                "it": "web",
                "scn": "ANON",
                "units": "C",
                "wrapodata": "false",
                "cuthour": "true",
                "latitude": round(loc.lat, 6),
                "longitude": round(loc.lon, 6),
            },
            ttl_s=self.settings.ttl_current_s, fixture="overview",
        )
        payload.raw_url = str(res.url)
        payload.cached = res.cached
        payload.fixture = res.fixture
        payload.latency_ms = res.elapsed_ms
        weather = self._weather_node(res.json())
        if not weather:
            payload.warnings.append("MSN payload had no weather node")
            return payload

        if Section.CURRENT in want:
            node = pick(weather, "current") or {}
            if node:
                payload.current = self._current(node, tz)
                payload.sections.add(Section.CURRENT)

        if Section.HOURLY in want:
            rows = list_of_dicts(weather, "hourly", "hourlyForecast")
            if not rows:
                rows = list_of_dicts(pick(weather, "forecast") or {}, "hourly")
            if rows:
                payload.hourly = self._hourly(rows, tz, hours, loc)
                payload.sections.add(Section.HOURLY)

        if Section.DAILY in want:
            rows = list_of_dicts(weather, "daily", "dailyForecast", "forecast")
            rows = [r for r in rows if self._looks_daily(r)]
            if rows:
                payload.daily = self._daily(rows, tz, days)
                payload.sections.add(Section.DAILY)

        if Section.ASTRO in want:
            astro = self._astro(weather, tz)
            if astro:
                payload.astro = [astro]
                payload.sections.add(Section.ASTRO)

        if Section.ALERTS in want:
            rows = list_of_dicts(weather, "alerts", "alert", "severeWeather")
            payload.alerts = self._alerts(rows)
            if rows:
                payload.sections.add(Section.ALERTS)
        return payload

    # --- structure discovery ----------------------------------------------
    @staticmethod
    def _weather_node(data: Any) -> dict | None:
        """Find the dict that actually holds the forecast, whatever the wrapper is."""
        wrapper = deep_find(data, lambda d: "weather" in d and isinstance(d.get("weather"), list))
        if wrapper:
            rows = [r for r in wrapper["weather"] if isinstance(r, dict)]
            if rows:
                return rows[0]
        return deep_find(data, lambda d: "current" in d or "forecast" in d)

    @staticmethod
    def _looks_daily(row: dict) -> bool:
        return any(k in row for k in ("date", "day", "valid", "dailyForecastData",
                                      "temperatureHigh", "highTemperature"))

    # --- parsers -----------------------------------------------------------
    def _current(self, node: dict, tz: ZoneInfo) -> Current:
        cond_raw = pick(node, "cap", "capDescription", "condition", "sky", "phrase", "shortDescription")
        temp = first_number(node, "temp", "temperature", "currentTemp")
        humidity = first_number(node, "rh", "humidity", "relativeHumidity")
        wind = first_number(node, "windSpeed", "wind", "windMph", "windKph")
        code = from_msn(pick(node, "skyCode", "iconId", "icon"))
        if code is Condition.UNKNOWN:
            code = from_text(str(cond_raw) if cond_raw else None)
        return Current(
            time=parse_dt(pick(node, "created", "time", "asOf", "lastUpdated", "valid"), tz),
            temp_c=temp,
            feels_like_c=first_number(node, "feels", "feelsLike", "feelsLikeTemp", "apparentTemp"),
            dew_point_c=first_number(node, "dewPoint", "dewpt") or dew_point_c(temp, humidity),
            humidity_pct=humidity,
            pressure_hpa=first_number(node, "pressure", "pressureMsl", "seaLevelPressure"),
            wind_kph=wind,
            wind_gust_kph=first_number(node, "windGust", "gust"),
            wind_dir_deg=first_number(node, "windDir", "windDirection", "windBearing"),
            wind_dir_cardinal=wind_direction_compass(
                first_number(node, "windDir", "windDirection", "windBearing")),
            wind_beaufort=beaufort(wind),
            cloud_cover_pct=first_number(node, "cloudCoverage", "cloudCover", "clouds"),
            visibility_km=first_number(node, "visibility", "vis"),
            uv_index=first_number(node, "uvIndex", "uv"),
            precip_mm=first_number(node, "precip", "precipitation", "rainfall"),
            condition=self.cond(code, raw=cond_raw, system="msn"),
        )

    def _hourly(self, rows: list[dict], tz: ZoneInfo, hours: int, loc: GeoPoint) -> list[Hour]:
        out: list[Hour] = []
        now = datetime.now(tz) - timedelta(hours=1)
        for row in rows:
            when = parse_dt(pick(row, "valid", "time", "date", "startTime", "timeUtc"), tz)
            if when is None or when < now:
                continue
            temp = first_number(row, "temp", "temperature")
            humidity = first_number(row, "rh", "humidity")
            raw_cond = pick(row, "cap", "condition", "phrase", "shortDescription")
            code = from_msn(pick(row, "skyCode", "iconId", "icon"))
            if code is Condition.UNKNOWN:
                code = from_text(str(raw_cond) if raw_cond else None)
            out.append(Hour(
                time=when, temp_c=temp,
                feels_like_c=first_number(row, "feels", "feelsLike"),
                dew_point_c=first_number(row, "dewPoint") or dew_point_c(temp, humidity),
                humidity_pct=humidity,
                pressure_hpa=first_number(row, "pressure"),
                wind_kph=first_number(row, "windSpeed", "wind"),
                wind_gust_kph=first_number(row, "windGust"),
                wind_dir_deg=first_number(row, "windDir", "windDirection"),
                cloud_cover_pct=first_number(row, "cloudCoverage", "cloudCover"),
                uv_index=first_number(row, "uvIndex", "uv"),
                visibility_km=first_number(row, "visibility"),
                precip_mm=first_number(row, "precip", "precipitation"),
                precip_prob_pct=first_number(row, "precipChance", "precipProbability",
                                             "precipitationChance"),
                condition=self.cond(code, raw=raw_cond, system="msn"),
            ))
            if len(out) >= hours:
                break
        return out

    def _daily(self, rows: list[dict], tz: ZoneInfo, days: int) -> list[Day]:
        out: list[Day] = []
        for row in rows[:days]:
            when = parse_dt(pick(row, "date", "valid", "day", "startTime"), tz)
            if when is None:
                continue
            raw_cond = pick(row, "cap", "condition", "phrase", "shortDescription")
            code = from_msn(pick(row, "skyCode", "iconId", "icon"))
            if code is Condition.UNKNOWN:
                code = from_text(str(raw_cond) if raw_cond else None)
            out.append(Day(
                date=when.date(),
                temp_max_c=first_number(row, "tempHi", "highTemperature", "temperatureHigh",
                                        "tempMax", "high"),
                temp_min_c=first_number(row, "tempLo", "lowTemperature", "temperatureLow",
                                        "tempMin", "low"),
                condition=self.cond(code, raw=raw_cond, system="msn"),
                condition_text=str(raw_cond) if isinstance(raw_cond, str) else None,
                sunrise=parse_dt(pick(row, "sunrise", "sunRise"), tz),
                sunset=parse_dt(pick(row, "sunset", "sunSet"), tz),
                precip_mm=first_number(row, "precip", "precipitation", "rainfall"),
                precip_prob_pct=first_number(row, "precipChance", "precipitationChance"),
                wind_max_kph=first_number(row, "windSpeed", "wind"),
                wind_gust_kph=first_number(row, "windGust"),
                wind_dir_deg=first_number(row, "windDir", "windDirection"),
                humidity_avg_pct=first_number(row, "rh", "humidity"),
                uv_index_max=first_number(row, "uvIndex", "uv"),
            ))
        return out

    def _astro(self, weather: dict, tz: ZoneInfo) -> Astro | None:
        node = pick(weather, "sunMoon", "astronomy", "sun") or deep_find(
            weather, lambda d: any(k in d for k in ("sunrise", "moonrise", "sunRise")))
        if not node:
            return None
        date_raw = parse_dt(pick(node, "date", "valid", "time"), tz)
        if date_raw is None:
            return None
        return Astro(
            date=date_raw.date(), timezone=str(tz),
            sunrise=parse_dt(pick(node, "sunrise", "sunRise"), tz),
            sunset=parse_dt(pick(node, "sunset", "sunSet"), tz),
            moonrise=parse_dt(pick(node, "moonrise", "moonRise"), tz),
            moonset=parse_dt(pick(node, "moonset", "moonSet"), tz),
            moon_phase_name=str(pick(node, "moonPhase", "moonPhaseName") or "") or None,
            computed=False,
        )

    def _alerts(self, rows: list[dict]) -> list[Alert]:
        out: list[Alert] = []
        for row in rows:
            title = pick(row, "title", "headline", "event", "name")
            if not title:
                continue
            out.append(Alert(
                id=str(pick(row, "id", "alertId") or f"msn-{len(out)}"),
                title=str(title),
                event=str(pick(row, "event", "type") or title),
                severity=str(pick(row, "severity", "severityLevel") or "").lower() or None,
                onset=parse_dt(pick(row, "start", "onset", "validFrom")),
                expires=parse_dt(pick(row, "end", "expires", "validTo")),
                description=pick(row, "description", "text", "detail"),
                source="msn",
            ))
        return out


__all__ = ["Msn"]
