"""AccuWeather (accuweather.com).

Two doors, and we knock on both:

1. **Licensed API** (`dataservice.accuweather.com`) when ``ACCUWEATHER_API_KEY`` is
   set. Documented, stable, and the right answer if you have a key.
2. **Web surface** (no key) otherwise:
   ``/web-api/autocomplete?query=…`` maps a place name to an AccuWeather location key,
   and ``/web-api/three-day-redirect?key=…`` answers with a 302 chain onto the
   canonical forecast document, which embeds the forecast as JSON in the page.
   That document is the same one the site renders, so it is the authority for what
   accuweather.com displays.

The web path is HTML/JSON-in-HTML and therefore the most fragile adapter here: the
parser looks for the embedded state blobs by name, then falls back to a strict
structural scan, and if it finds nothing it says so instead of guessing. Use
``/v1/raw/accuweather`` to see exactly what came back.

Endpoint evidence: `docs/ENDPOINTS.md#accuweather` (autocomplete + redirect chain
observed; page payload location *inferred*, verify with `weatherapi probe`).
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from ..core.codes import from_accuweather
from ..core.models import Current, Day, GeoPoint, Hour
from ..core.tolerant import deep_find, number, parse_dt, pick
from ..core.units import beaufort, wind_direction_compass
from .base import Meta, Provider, ProviderPayload, Section, Unsupported

AUTOCOMPLETE = "https://www.accuweather.com/web-api/autocomplete"
THREE_DAY = "https://www.accuweather.com/web-api/three-day-redirect"

API = "https://dataservice.accuweather.com"
API_GEO = f"{API}/locations/v1/cities/geoposition/search"
API_CURRENT = f"{API}/currentconditions/v1/{{key}}"
API_DAILY = f"{API}/forecasts/v1/daily/5day/{{key}}"
API_HOURLY = f"{API}/forecasts/v1/hourly/12hour/{{key}}"

_STATE_MARKERS = (
    "__NEXT_DATA__", "__INITIAL_DATA__", "__INITIAL_STATE__", "window.__data",
    "window.__STATE__", "window.__PRELOADED_STATE__",
)


def _embedded_json(html: str) -> dict | None:
    """Pull the biggest embedded JSON object out of a page, whatever it is called."""
    # 1. Named state blobs.
    for marker in _STATE_MARKERS:
        idx = html.find(marker)
        if idx == -1:
            continue
        brace = html.find("{", idx)
        if brace == -1:
            continue
        blob = _balanced(html, brace)
        if blob:
            try:
                return json.loads(blob)
            except json.JSONDecodeError:
                continue
    # 2. JSON-LD.
    for match in re.finditer(r'<script[^>]+type="application/ld\+json"[^>]*>(.*?)</script>',
                             html, re.S | re.I):
        try:
            data = json.loads(match.group(1))
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict) and any(k in data for k in ("@graph", "mainEntity", "weather")):
            return data
    # 3. Largest inline JSON object with a temperature-ish key.
    best: dict | None = None
    best_size = 0
    for match in re.finditer(r"\{", html):
        blob = _balanced(html, match.start())
        if not blob or len(blob) < 500 or "temp" not in blob.lower():
            continue
        try:
            data = json.loads(blob)
        except json.JSONDecodeError:
            continue
        size = len(blob)
        if isinstance(data, dict) and size > best_size:
            best, best_size = data, size
    return best


def _balanced(text: str, start: int) -> str | None:
    """Return the balanced {...} substring starting at `start`, respecting strings."""
    depth = 0
    in_string = False
    escape = False
    for i in range(start, min(len(text), start + 2_000_000)):
        ch = text[i]
        if in_string:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start:i + 1]
    return None


def _metric_value(value: Any) -> float | None:
    """AccuWeather wraps numbers in unit blocks: {"Metric": {"Value": 11.0, "Unit": "C"}}.

    The wrapper can also be absent (unit already metric) or nested one level deeper,
    so unwrap until a number falls out.
    """
    if value is None:
        return None
    if isinstance(value, dict):
        for key in ("Metric", "Value", "metric", "value", "Imperial"):
            if key in value:
                found = _metric_value(value[key])
                if found is not None:
                    return found
        return None
    return number(value)


class AccuWeather(Provider):
    meta = Meta(
        id="accuweather",
        name="AccuWeather",
        site="https://www.accuweather.com/",
        docs="https://developer.accuweather.com/documentation",
        attribution="Weather data from AccuWeather",
        license="AccuWeather terms; web surface is unofficial",
        auth="publishable_key",
        capabilities=(Section.CURRENT, Section.HOURLY, Section.DAILY),
        weight=0.9,
        rate_limit="Licensed tier by key; web surface be conservative",
        status="experimental",
        evidence="observed",
        notes="Uses the licensed API when a key is present, else the site's own web-api.",
    )

    @property
    def licensed(self) -> bool:
        return bool(self.settings.accuweather_api_key)

    async def resolve(self, loc: GeoPoint) -> dict[str, str]:
        if "accuweather" in loc.ids:
            return loc.ids
        if self.licensed:
            res = await self.client.get(
                "accuweather", API_GEO,
                params={"apikey": self.settings.accuweather_api_key,
                        "q": f"{loc.lat},{loc.lon}"},
                ttl_s=self.settings.ttl_geocode_s, fixture="geoposition")
            key = pick(res.json(), "Key")
            if key:
                loc.ids["accuweather"] = str(key)
                return loc.ids
        query = loc.name or ""
        if not query:
            raise Unsupported("accuweather: needs a place name to resolve a location key")
        res = await self.client.get(
            "accuweather", AUTOCOMPLETE,
            params={"query": query, "language": "en-us", "r": int(datetime.now().timestamp())},
            ttl_s=self.settings.ttl_geocode_s, fixture="autocomplete")
        rows = res.json()
        if isinstance(rows, dict):
            rows = rows.get("Data") or rows.get("results") or []
        candidates = [r for r in rows if isinstance(r, dict) and r.get("key")]
        if not candidates:
            raise Unsupported(f"accuweather: no match for {query!r}")

        def distance(row: dict) -> float:
            geo = pick(row, "geoPosition") or {}
            try:
                return (abs(float(pick(geo, "Latitude")) - loc.lat)
                        + abs(float(pick(geo, "Longitude")) - loc.lon))
            except (TypeError, ValueError):
                return 99.0

        best = min(candidates, key=distance)
        loc.ids["accuweather"] = str(best["key"])
        return loc.ids

    async def fetch(self, loc: GeoPoint, want: set[str], *, hours: int,
                    days: int) -> ProviderPayload:
        payload = self.payload()
        tz = ZoneInfo(loc.timezone) if loc.timezone else ZoneInfo("UTC")
        await self.resolve(loc)
        key = loc.ids.get("accuweather")
        if not key:
            raise Unsupported("accuweather: unresolved location")

        if self.licensed:
            return await self._fetch_licensed(key, loc, want, hours, days, tz, payload)
        return await self._fetch_web(key, loc, want, hours, days, tz, payload)

    # --- licensed API ------------------------------------------------------
    async def _fetch_licensed(self, key: str, loc: GeoPoint, want: set[str], hours: int,
                              days: int, tz: ZoneInfo, payload: ProviderPayload) -> ProviderPayload:
        params = {"apikey": self.settings.accuweather_api_key, "details": "true",
                  "metric": "true"}
        if Section.CURRENT in want:
            res = await self.client.get("accuweather", API_CURRENT.format(key=key),
                                        params=params, ttl_s=self.settings.ttl_current_s,
                                        fixture="current")
            rows = res.json() or []
            if rows:
                payload.current = self._api_current(rows[0], tz)
                payload.sections.add(Section.CURRENT)
        if Section.HOURLY in want:
            res = await self.client.get("accuweather", API_HOURLY.format(key=key),
                                        params=params, ttl_s=self.settings.ttl_hourly_s,
                                        fixture="hourly")
            payload.hourly = [self._api_hour(row, tz) for row in (res.json() or [])][:hours]
            payload.sections.add(Section.HOURLY)
        if Section.DAILY in want:
            res = await self.client.get("accuweather", API_DAILY.format(key=key),
                                        params=params, ttl_s=self.settings.ttl_daily_s,
                                        fixture="daily")
            payload.daily = [self._api_day(row, tz) for row in
                             ((res.json() or {}).get("DailyForecasts") or [])][:days]
            payload.sections.add(Section.DAILY)
        return payload

    def _api_current(self, row: dict, tz: ZoneInfo) -> Current:
        metric = pick(row, "Metric") or {}
        wind = pick(metric, "Wind") or {}
        temp = number(pick(metric, "Temperature"))
        code = from_accuweather(pick(row, "WeatherIcon"))
        return Current(
            time=parse_dt(pick(row, "EpochTime", "LocalObservationDateTime"), tz),
            temp_c=temp, feels_like_c=number(pick(metric, "RealFeelTemperature")),
            dew_point_c=number(pick(metric, "DewPoint")),
            humidity_pct=number(pick(row, "RelativeHumidity")),
            pressure_hpa=number(pick(metric, "Pressure")),
            wind_kph=number(pick(wind, "Speed")),
            wind_gust_kph=number(pick(wind, "Gust")),
            wind_dir_deg=number(pick(wind, "Direction", "Degrees")),
            wind_dir_cardinal=wind_direction_compass(number(pick(wind, "Degrees"))),
            wind_beaufort=beaufort(number(pick(wind, "Speed"))),
            cloud_cover_pct=number(pick(row, "CloudCover")),
            visibility_km=number(pick(metric, "Visibility")),
            uv_index=number(pick(row, "UVIndex")),
            precip_mm=number(pick(metric, "Precip1hr", "Precipitation")),
            condition=self.cond(code, raw=pick(row, "WeatherIcon"), system="accuweather"),
            is_day=bool(pick(row, "IsDayTime")) if pick(row, "IsDayTime") is not None else None,
        )

    def _api_hour(self, row: dict, tz: ZoneInfo) -> Hour:
        return Hour(
            time=parse_dt(pick(row, "EpochDateTime", "DateTime"), tz) or datetime.now(tz),
            temp_c=number(pick(row, "Temperature", "TemperatureValue")),
            feels_like_c=number(pick(row, "RealFeelTemperature")),
            humidity_pct=number(pick(row, "RelativeHumidity")),
            wind_kph=number(pick(row, "WindSpeed")),
            wind_gust_kph=number(pick(row, "WindGust")),
            wind_dir_deg=number(pick(row, "WindDirection")),
            cloud_cover_pct=number(pick(row, "CloudCover")),
            uv_index=number(pick(row, "UVIndex")),
            precip_mm=number(pick(row, "PrecipitationValue", "TotalLiquid")),
            precip_prob_pct=number(pick(row, "PrecipitationProbability")),
            condition=self.cond(from_accuweather(pick(row, "WeatherIcon")),
                                raw=pick(row, "WeatherIcon"), system="accuweather"),
            is_day=bool(pick(row, "IsDaylight")) if pick(row, "IsDaylight") is not None else None,
        )

    def _api_day(self, row: dict, tz: ZoneInfo) -> Day:
        day = pick(row, "Day") or {}
        temp = pick(row, "Temperature") or {}
        return Day(
            date=(parse_dt(pick(row, "Date"), tz) or datetime.now(tz)).date(),
            temp_max_c=number(pick(temp, "Maximum")),
            temp_min_c=number(pick(temp, "Minimum")),
            condition=self.cond(from_accuweather(pick(day, "Icon")), raw=pick(day, "Icon"),
                                system="accuweather"),
            condition_text=pick(day, "LongPhrase", "IconPhrase"),
            sunrise=parse_dt(pick(row, "Sun", "Sunrise"), tz),
            sunset=parse_dt(pick(pick(row, "Sun") or {}, "Set", "Sunset"), tz),
            precip_mm=number(pick(day, "TotalLiquidValue", "TotalLiquid")),
            precip_prob_pct=number(pick(day, "PrecipitationProbability")),
            wind_max_kph=number(pick(pick(day, "Wind") or {}, "Speed")),
            wind_gust_kph=number(pick(pick(day, "WindGust") or {}, "Speed")),
            wind_dir_deg=number(pick(pick(day, "Wind") or {}, "Degrees")),
            humidity_avg_pct=number(pick(day, "RelativeHumidity")),
            uv_index_max=number(pick(row, "AirAndPollen", "UVIndex")) if isinstance(
                pick(row, "AirAndPollen"), dict) else number(pick(day, "UVIndex")),
        )

    # --- web surface -------------------------------------------------------
    async def _fetch_web(self, key: str, loc: GeoPoint, want: set[str], hours: int,
                         days: int, tz: ZoneInfo, payload: ProviderPayload) -> ProviderPayload:
        res = await self.client.get(
            "accuweather", THREE_DAY, params={"key": key},
            ttl_s=self.settings.ttl_daily_s, fixture="three_day", expect="html")
        payload.raw_url = str(res.url)
        payload.cached = res.cached
        payload.fixture = res.fixture
        payload.latency_ms = res.elapsed_ms
        data = _embedded_json(res.text)
        if not data:
            payload.warnings.append(
                "accuweather: page contained no recognisable embedded forecast state "
                "(the web surface changed; run `weatherapi probe accuweather`)")
            return payload

        current_node = deep_find(data, lambda d: any(k in d for k in ("TemperatureSummary", "EpochTime")))
        daily_rows = self._daily_rows(data)
        hourly_rows = []
        for name in ("hourly", "HourlyForecasts", "hourlyForecast"):
            holder = deep_find(data, lambda d, n=name: isinstance(d.get(n), list))
            if holder:
                hourly_rows = [r for r in holder[name] if isinstance(r, dict)]
                if hourly_rows:
                    break

        if Section.DAILY in want and daily_rows:
            payload.daily = [self._web_day(row, tz) for row in daily_rows[:days]]
            payload.sections.add(Section.DAILY)
        if Section.HOURLY in want and hourly_rows:
            payload.hourly = [self._api_hour(row, tz) for row in hourly_rows][:hours]
            payload.sections.add(Section.HOURLY)
        if Section.CURRENT in want and current_node:
            payload.current = self._web_current(current_node, tz)
            payload.sections.add(Section.CURRENT)
        if not payload.has_anything():
            payload.warnings.append("accuweather: parsed state but found no usable sections")
        return payload

    @staticmethod
    def _daily_rows(data: dict) -> list[dict]:
        """Find the daily array wherever the page put it (usually several levels down)."""
        for name in ("DailyForecasts", "dailyForecast", "DailyForecast", "forecasts"):
            holder = deep_find(data, lambda d, n=name: isinstance(d.get(n), list))
            if holder:
                rows = [r for r in holder[name] if isinstance(r, dict)]
                rows = [r for r in rows
                        if any(k in r for k in ("Temperature", "Date", "EpochDate"))]
                if rows:
                    return rows
        found = deep_find(data, lambda d: "Temperature" in d and "Date" in d)
        return [found] if found else []

    def _web_current(self, node: dict, tz: ZoneInfo) -> Current:
        temp = _metric_value(pick(node, "Temperature"))
        if temp is None:
            summary = pick(node, "TemperatureSummary") or {}
            temp = _metric_value(pick(summary, "Past24HourRange")) or _metric_value(
                pick(pick(summary, "Past24HourRange") or {}, "Maximum"))
        return Current(
            time=parse_dt(pick(node, "EpochTime", "LocalObservationDateTime"), tz),
            temp_c=temp,
            humidity_pct=number(pick(node, "RelativeHumidity")),
            wind_kph=_metric_value(pick(node, "Wind")) or number(pick(node, "WindSpeed")),
            condition=self.cond(from_accuweather(pick(node, "WeatherIcon")),
                                raw=pick(node, "WeatherIcon"), system="accuweather"),
        )

    def _web_day(self, row: dict, tz: ZoneInfo) -> Day:
        temp = pick(row, "Temperature") or {}
        day = pick(row, "Day") or {}
        return Day(
            date=(parse_dt(pick(row, "EpochDate", "Date"), tz) or datetime.now(tz)).date(),
            temp_max_c=_metric_value(pick(temp, "Maximum")),
            temp_min_c=_metric_value(pick(temp, "Minimum")),
            condition=self.cond(from_accuweather(pick(day, "Icon")), raw=pick(day, "Icon"),
                                system="accuweather"),
            condition_text=pick(day, "IconPhrase", "LongPhrase"),
            precip_prob_pct=number(pick(day, "PrecipitationProbability")),
            precip_mm=number(pick(day, "TotalLiquid")),
        )


__all__ = ["AccuWeather"]
