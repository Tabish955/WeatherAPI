"""BBC Weather (bbc.com/weather) -- the broker API behind the pages.

bbc.co.uk/weather is a thin client over three public services:

  locator-service.api.bbci.co.uk/locations      place name -> BBC location id
  weather-broker-cdn.api.bbci.co.uk/en/forecast/aggregated/{id}   daily + hourly
  weather-broker-cdn.api.bbci.co.uk/en/observation/{id}           nearest station
  weather-broker-cdn.api.bbci.co.uk/en/forecast/rss/3day/{id}     RSS fallback

No login, no cookies; the locator takes the publishable ``api_key`` that the BBC's
own front end ships. The aggregated payload is the interesting one: each day carries
``detailed.reports[]`` with a period, weather type, temperatures, precipitation,
humidity, pressure, visibility and UV -- i.e. essentially a full daily row plus
timeslots, which is exactly what the site's own pages render.

Endpoint evidence: `docs/ENDPOINTS.md#bbc-weather` (publishable key, observed in the
BBC front end and in long-lived third-party clients such as KDE's bbcukmet ion).
"""

from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from ..core.codes import from_bbc
from ..core.models import Current, Day, GeoPoint, Hour
from ..core.tolerant import list_of_dicts, number, parse_dt, pick
from ..core.units import beaufort
from .base import Meta, Provider, ProviderPayload, Section, Unsupported

LOCATOR = "https://locator-service.api.bbci.co.uk/locations"
AGGREGATED = "https://weather-broker-cdn.api.bbci.co.uk/en/forecast/aggregated/{id}"
OBSERVATION = "https://weather-broker-cdn.api.bbci.co.uk/en/observation/{id}"


class Bbc(Provider):
    meta = Meta(
        id="bbc",
        name="BBC Weather",
        site="https://www.bbc.com/weather",
        docs="https://www.bbc.co.uk/weather",
        attribution="Weather data from BBC Weather",
        license="BBC terms; unofficial endpoint",
        auth="publishable_key",
        capabilities=(Section.CURRENT, Section.HOURLY, Section.DAILY),
        weight=0.8,
        rate_limit="Unspecified; be conservative (1 call / 15 min per location)",
        status="stable",
        evidence="observed",
        notes="Met Office UKMO data underneath. Excellent UK coverage, decent worldwide.",
    )

    async def resolve(self, loc: GeoPoint) -> dict[str, str]:
        """BBC needs its own location id; the locator turns a place name into one."""
        query = loc.name or f"{loc.lat},{loc.lon}"
        res = await self.client.get(
            "bbc", LOCATOR,
            params={"api_key": self.settings.bbc_locator_key, "s": query, "stack": "aws",
                    "locale": "en", "filter": "international",
                    "place-types": "settlement,airport,district", "sort": "confidence"},
            ttl_s=self.settings.ttl_geocode_s, fixture="locator",
        )
        suggestions = (res.json() or {}).get("suggestions") or []
        if not suggestions:
            raise Unsupported(f"bbc: no location match for {query!r}")
        # Prefer the candidate geographically closest to the requested point.
        def distance(item: dict) -> float:
            geo = item.get("geo") or {}
            try:
                return abs(float(geo.get("latitude")) - loc.lat) + abs(float(geo.get("longitude")) - loc.lon)
            except (TypeError, ValueError):
                return 999.0
        best = min(suggestions, key=distance)
        loc.ids["bbc"] = str(best.get("id"))
        return {"bbc": str(best.get("id"))}

    async def fetch(self, loc: GeoPoint, want: set[str], *, hours: int,
                    days: int) -> ProviderPayload:
        payload = self.payload()
        if "bbc" not in loc.ids:
            await self.resolve(loc)
        location_id = loc.ids.get("bbc")
        if not location_id:
            raise Unsupported("bbc: unresolved location")
        tz = ZoneInfo(loc.timezone) if loc.timezone else ZoneInfo("UTC")

        if want & {Section.DAILY, Section.HOURLY}:
            res = await self.client.get(
                "bbc", AGGREGATED.format(id=location_id),
                ttl_s=self.settings.ttl_daily_s, fixture="aggregated")
            payload.raw_url = str(res.url)
            payload.cached = res.cached
            payload.fixture = res.fixture
            payload.latency_ms = res.elapsed_ms
            data = res.json()
            reports = self._reports(data)
            if Section.DAILY in want:
                payload.daily = self._daily(reports, tz, days)
                payload.sections.add(Section.DAILY)
            if Section.HOURLY in want:
                payload.hourly = self._hourly(reports, tz, hours, loc)
                payload.sections.add(Section.HOURLY)

        if Section.CURRENT in want:
            try:
                res = await self.client.get(
                    "bbc", OBSERVATION.format(id=location_id),
                    ttl_s=self.settings.ttl_current_s, fixture="observation")
                payload.current = self._observation(res.json(), tz)
                payload.sections.add(Section.CURRENT)
            except Exception as exc:  # noqa: BLE001 - observation is optional
                payload.warnings.append(f"observation unavailable: {exc}")
        return payload

    # --- parsers -----------------------------------------------------------
    @staticmethod
    def _reports(data: dict) -> list[dict]:
        out: list[dict] = []
        for forecast in (data.get("forecasts") or []):
            detailed = forecast.get("detailed") or {}
            for report in (detailed.get("reports") or []):
                if isinstance(report, dict):
                    out.append(report)
        if not out:
            out = list_of_dicts(data, "reports", "forecasts")
        return out

    def _daily(self, reports: list[dict], tz: ZoneInfo, days: int) -> list[Day]:
        # The aggregated feed repeats daytime/nighttime rows per date; fold by date.
        by_date: dict = {}
        for report in reports:
            stamp = (report.get("localDateISO") or report.get("localDate")
                     or pick(report, "localDate", "date"))
            if not stamp:
                continue
            when = parse_dt(str(stamp)[:10], tz)
            if when is None:
                continue
            day = when.date()
            entry = by_date.setdefault(day, {"max": None, "min": None, "rows": []})
            temperature = report.get("temperature") or {}
            high = number(pick(temperature, "max")) if isinstance(temperature, dict) else number(temperature)
            low = number(pick(temperature, "min")) if isinstance(temperature, dict) else None
            if high is not None:
                entry["max"] = high if entry["max"] is None else max(entry["max"], high)
            if low is not None:
                entry["min"] = low if entry["min"] is None else min(entry["min"], low)
            entry["rows"].append(report)

        out: list[Day] = []
        for day in sorted(by_date)[:days]:
            rows = by_date[day]["rows"]
            primary = next((r for r in rows if pick(r, "isNight") is False), rows[0])
            precip = 0.0
            for row in rows:
                block = pick(row, "precipitation") or {}
                value = number(pick(block, "total")) if isinstance(block, dict) else number(block)
                precip = max(precip, value or 0.0)
            uv = max([number(pick(r, "uvIndex")) or 0 for r in rows] or [0])
            code = from_bbc(pick(primary, "weatherType"))
            out.append(Day(
                date=day,
                temp_max_c=by_date[day]["max"], temp_min_c=by_date[day]["min"],
                condition=self.cond(code, raw=pick(primary, "weatherType"), system="bbc"),
                condition_text=pick(primary, "enhancedWeatherDescription")
                or pick(primary, "weatherTypeText"),
                precip_mm=round(precip, 2) if precip else None,
                precip_prob_pct=number(pick(pick(primary, "precipitation") or {}, "probability")),
                wind_max_kph=number(pick(primary, "windSpeedKph")),
                wind_gust_kph=number(pick(primary, "gustSpeedKph")),
                wind_dir_deg=None,
                humidity_avg_pct=number(pick(primary, "humidity")),
                pressure_hpa=number(pick(primary, "pressure")),
                uv_index_max=round(uv, 1) if uv else None,
            ))
        return out

    def _hourly(self, reports: list[dict], tz: ZoneInfo, hours: int,
                loc: GeoPoint) -> list[Hour]:
        out: list[Hour] = []
        now = datetime.now(tz) - timedelta(hours=1)
        for report in reports:
            for slot in (report.get("timeslots") or []):
                when = parse_dt(pick(slot, "startTime", "slot", "time", "localTime"), tz)
                if when is None or when < now:
                    continue
                code = from_bbc(pick(slot, "weatherType") or pick(report, "weatherType"))
                out.append(Hour(
                    time=when,
                    temp_c=number(pick(slot, "temperature"))
                    or number(pick(slot, "temperatureC")),
                    feels_like_c=number(pick(slot, "feelsLikeTemperature")),
                    humidity_pct=number(pick(slot, "humidity")),
                    wind_kph=number(pick(slot, "windSpeedKph")),
                    wind_gust_kph=number(pick(slot, "gustSpeedKph")),
                    wind_dir_deg=None,
                    precip_mm=number(pick(slot, "precipitation")),
                    precip_prob_pct=number(pick(slot, "precipitationProbability")),
                    condition=self.cond(code, raw=pick(slot, "weatherType"), system="bbc"),
                ))
                if len(out) >= hours:
                    return out
        return out

    def _observation(self, data: dict, tz: ZoneInfo) -> Current | None:
        rows = data.get("observations") or []
        if not rows:
            return None
        row = rows[0]
        temperature = pick(row, "temperature") or {}
        wind = pick(row, "wind") or {}
        temp_c = number(pick(temperature, "C")) if isinstance(temperature, dict) else number(temperature)
        wind_kph = number(pick(wind, "windSpeedKph")) if isinstance(wind, dict) else None
        station = pick(data, "station") or {}
        return Current(
            time=parse_dt(pick(row, "updateTimestamp", "localTime", "localDate"), tz),
            temp_c=temp_c,
            humidity_pct=number(pick(row, "humidityPercent", "humidity")),
            pressure_hpa=number(pick(row, "pressureMb", "pressure")),
            wind_kph=wind_kph,
            wind_dir_deg=None,
            wind_dir_cardinal=(str(pick(wind, "windDirectionAbbreviation"))
                               if isinstance(wind, dict) and pick(wind, "windDirectionAbbreviation") else None),
            wind_beaufort=beaufort(wind_kph),
            visibility_km=_visibility_km(pick(row, "visibility")),
            station=str(pick(station, "name") or "") or None,
        )


def _visibility_km(text) -> float | None:
    """BBC publishes visibility as a code: UN=unknown, VP<1km, P=1-4, M=4-10, G=10-20, VG>20."""
    if not text:
        return None
    mapping = {"UN": None, "VP": 0.5, "P": 2.5, "M": 7.0, "MO": 7.0, "G": 15.0,
               "GO": 15.0, "VG": 25.0, "EX": 40.0}
    return mapping.get(str(text).strip().upper())


__all__ = ["Bbc"]
