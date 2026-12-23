"""MET Norway (yr.no) -- Locationforecast 2.0.

One of the most trustworthy free feeds in existence: a 1 km / 2.5 km Nordic model for
Scandinavia blended into ECMWF/ICON elsewhere, with honest timestamps and no key. It
does require a descriptive ``User-Agent`` with contact details -- we send one.

Endpoint evidence: `docs/ENDPOINTS.md#met-norway` (public terms, documented API).
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date as Date
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from ..core.astro import is_daylight
from ..core.codes import Condition
from ..core.models import Current, Day, GeoPoint, Hour
from ..core.units import (beaufort, dew_point_c, ms_to_kmh, wind_direction_compass)
from .base import Meta, Provider, ProviderPayload, Section

FORECAST = "https://api.met.no/weatherapi/locationforecast/2.0/compact"

#: MET Norway symbol_code vocabulary -> canonical condition. The suffix (_day/_night/
#: _polartwilight) is stripped before lookup; severity variants are included explicitly.
SYMBOLS: dict[str, Condition] = {
    "clearsky": Condition.CLEAR,
    "fair": Condition.MOSTLY_CLEAR,
    "partlycloudy": Condition.PARTLY_CLOUDY,
    "cloudy": Condition.CLOUDY,
    "fog": Condition.FOG,
    "lightrain": Condition.LIGHT_RAIN,
    "rain": Condition.RAIN,
    "heavyrain": Condition.HEAVY_RAIN,
    "lightrainshowers": Condition.SHOWERS,
    "rainshowers": Condition.SHOWERS,
    "heavyrainshowers": Condition.HEAVY_SHOWERS,
    "lightrainandthunder": Condition.THUNDERSTORM,
    "rainandthunder": Condition.THUNDERSTORM,
    "heavyrainandthunder": Condition.SEVERE_THUNDERSTORM,
    "lightsleet": Condition.SLEET,
    "sleet": Condition.SLEET,
    "heavysleet": Condition.SLEET,
    "lightsleetshowers": Condition.SLEET,
    "sleetshowers": Condition.SLEET,
    "heavysleetshowers": Condition.SLEET,
    "lightsnow": Condition.LIGHT_SNOW,
    "snow": Condition.SNOW,
    "heavysnow": Condition.HEAVY_SNOW,
    "lightsnowshowers": Condition.LIGHT_SNOW,
    "snowshowers": Condition.SNOW,
    "heavysnowshowers": Condition.HEAVY_SNOW,
    "lightssleetandthunder": Condition.SLEET,
    "sleetandthunder": Condition.SLEET,
    "heavysleetandthunder": Condition.SLEET,
    "lightsnowandthunder": Condition.LIGHT_SNOW,
    "snowandthunder": Condition.SNOW,
    "heavysnowandthunder": Condition.HEAVY_SNOW,
}


def symbol_to_condition(symbol: str | None) -> Condition:
    if not symbol:
        return Condition.UNKNOWN
    base = symbol.split("_")[0]
    return SYMBOLS.get(base, Condition.UNKNOWN)


def _f(v: Any) -> float | None:
    try:
        return None if v is None else round(float(v), 3)
    except (TypeError, ValueError):
        return None


def _dt(text: str | None) -> datetime | None:
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None


class MetNo(Provider):
    meta = Meta(
        id="met_no",
        name="MET Norway (yr.no)",
        site="https://www.yr.no/",
        docs="https://api.met.no/weatherapi/locationforecast/2.0/documentation",
        attribution="Weather data from MET Norway (NLOD / CC BY 4.0)",
        license="NLOD 1.0 / CC BY 4.0",
        auth="none",
        capabilities=(Section.CURRENT, Section.HOURLY, Section.DAILY),
        weight=1.0,
        rate_limit="20 req/s; requires identifying User-Agent",
        status="stable",
        evidence="observed",
        notes="Global, best in the Nordics. Compact format keeps responses ~200 KB.",
    )

    async def fetch(self, loc: GeoPoint, want: set[str], *, hours: int,
                    days: int) -> ProviderPayload:
        payload = self.payload()
        tz = ZoneInfo(loc.timezone) if loc.timezone else ZoneInfo("UTC")
        res = await self.client.get(
            "met_no", FORECAST,
            params={"lat": round(loc.lat, 5), "lon": round(loc.lon, 5)},
            headers={"Accept": "application/json"},
            ttl_s=self.settings.ttl_hourly_s, fixture="forecast",
        )
        payload.raw_url = str(res.url)
        payload.cached = res.cached
        payload.fixture = res.fixture
        payload.latency_ms = res.elapsed_ms
        series = ((res.json().get("properties") or {}).get("timeseries") or [])
        if not series:
            return payload

        now = datetime.now(ZoneInfo("UTC"))
        if Section.CURRENT in want:
            nearest = min(series, key=lambda e: abs((_dt(e.get("time")) or now) - now))
            payload.current = self._current(nearest, loc)
            payload.sections.add(Section.CURRENT)

        if Section.HOURLY in want:
            payload.hourly = self._hourly(series, tz, hours, loc)
            payload.sections.add(Section.HOURLY)

        if Section.DAILY in want:
            payload.daily = self._daily(series, tz, days)
            payload.sections.add(Section.DAILY)
        return payload

    # --- parsers -----------------------------------------------------------
    def _current(self, entry: dict, loc: GeoPoint) -> Current:
        details = ((entry.get("data") or {}).get("instant") or {}).get("details") or {}
        n1 = ((entry.get("data") or {}).get("next_1_hours") or {}).get("summary") or {}
        when = _dt(entry.get("time"))
        wind = ms_to_kmh(_f(details.get("wind_speed")))
        temp = _f(details.get("air_temperature"))
        humidity = _f(details.get("relative_humidity"))
        return Current(
            time=when, temp_c=temp,
            dew_point_c=_f(details.get("dew_point_temperature")) or dew_point_c(temp, humidity),
            humidity_pct=humidity,
            pressure_hpa=_f(details.get("air_pressure_at_sea_level")),
            wind_kph=wind,
            wind_gust_kph=ms_to_kmh(_f(details.get("wind_speed_of_gust"))),
            wind_dir_deg=_f(details.get("wind_from_direction")),
            wind_dir_cardinal=wind_direction_compass(_f(details.get("wind_from_direction"))),
            wind_beaufort=beaufort(wind),
            cloud_cover_pct=_f(details.get("cloud_area_fraction")),
            condition=self.cond(symbol_to_condition(n1.get("symbol_code")),
                                raw=n1.get("symbol_code"), system="metno_symbol"),
            is_day=is_daylight(when, loc.lat, loc.lon) if when else None,
        )

    def _hourly(self, series: list[dict], tz: ZoneInfo, hours: int,
                loc: GeoPoint) -> list[Hour]:
        out: list[Hour] = []
        now = datetime.now(ZoneInfo("UTC")) - timedelta(hours=1)
        for entry in series:
            when = _dt(entry.get("time"))
            if when is None or when < now:
                continue
            data = entry.get("data") or {}
            details = (data.get("instant") or {}).get("details") or {}
            n1 = data.get("next_1_hours") or {}
            local = when.astimezone(tz)
            temp = _f(details.get("air_temperature"))
            humidity = _f(details.get("relative_humidity"))
            out.append(Hour(
                time=local, temp_c=temp,
                dew_point_c=_f(details.get("dew_point_temperature")) or dew_point_c(temp, humidity),
                humidity_pct=humidity,
                pressure_hpa=_f(details.get("air_pressure_at_sea_level")),
                wind_kph=ms_to_kmh(_f(details.get("wind_speed"))),
                wind_gust_kph=ms_to_kmh(_f(details.get("wind_speed_of_gust"))),
                wind_dir_deg=_f(details.get("wind_from_direction")),
                cloud_cover_pct=_f(details.get("cloud_area_fraction")),
                precip_mm=_f((n1.get("details") or {}).get("precipitation_amount")),
                precip_prob_pct=_f((n1.get("details") or {}).get("probability_of_precipitation")),
                condition=self.cond(symbol_to_condition((n1.get("summary") or {}).get("symbol_code")),
                                    raw=(n1.get("summary") or {}).get("symbol_code"),
                                    system="metno_symbol"),
                is_day=is_daylight(local, loc.lat, loc.lon),
            ))
            if len(out) >= hours:
                break
        return out

    def _daily(self, series: list[dict], tz: ZoneInfo, days: int) -> list[Day]:
        """Aggregate the time series into local calendar days."""
        buckets: dict[Date, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
        symbols: dict[Date, list[Condition]] = defaultdict(list)
        precip: dict[Date, float] = defaultdict(float)

        for entry in series:
            when = _dt(entry.get("time"))
            if when is None:
                continue
            local = when.astimezone(tz)
            day = local.date()
            data = entry.get("data") or {}
            details = (data.get("instant") or {}).get("details") or {}
            if details.get("air_temperature") is not None:
                buckets[day]["temp"].append(float(details["air_temperature"]))
            if details.get("wind_speed") is not None:
                buckets[day]["wind"].append(float(details["wind_speed"]))
            if details.get("wind_speed_of_gust") is not None:
                buckets[day]["gust"].append(float(details["wind_speed_of_gust"]))
            if details.get("relative_humidity") is not None:
                buckets[day]["humidity"].append(float(details["relative_humidity"]))
            if details.get("cloud_area_fraction") is not None:
                buckets[day]["cloud"].append(float(details["cloud_area_fraction"]))
            for block in ("next_1_hours", "next_6_hours"):
                chunk = data.get(block) or {}
                amount = (chunk.get("details") or {}).get("precipitation_amount")
                if amount is not None:
                    precip[day] += float(amount) * (1 if block == "next_1_hours" else 0)
                code = (chunk.get("summary") or {}).get("symbol_code")
                if code and block == "next_6_hours":
                    symbols[day].append(symbol_to_condition(code))

        out: list[Day] = []
        for day in sorted(buckets)[:days]:
            temps = buckets[day]["temp"]
            winds = buckets[day]["wind"]
            hums = buckets[day]["humidity"]
            clouds = buckets[day]["cloud"]
            from ..core.codes import merge_conditions
            out.append(Day(
                date=day,
                temp_max_c=round(max(temps), 2) if temps else None,
                temp_min_c=round(min(temps), 2) if temps else None,
                temp_avg_c=round(sum(temps) / len(temps), 2) if temps else None,
                wind_max_kph=round(ms_to_kmh(max(winds)) or 0, 2) if winds else None,
                wind_gust_kph=round(ms_to_kmh(max(buckets[day]["gust"])) or 0, 2)
                if buckets[day]["gust"] else None,
                humidity_avg_pct=round(sum(hums) / len(hums), 1) if hums else None,
                cloud_cover_pct=round(sum(clouds) / len(clouds), 1) if clouds else None,
                precip_mm=round(precip.get(day, 0.0), 2) if precip.get(day) else None,
                condition=self.cond(merge_conditions(symbols[day]), system="metno_symbol")
                if symbols[day] else None,
            ))
        return out


__all__ = ["MetNo", "SYMBOLS", "symbol_to_condition"]
