"""NOAA / National Weather Service -- the official voice inside the United States.

NWS is not a scraper target, it is a first-class public API, and for US points it
should always outrank commercial resellers: it is the source they license. It also
gives us something the others do not -- genuine CAP alert polygons.

Two-step discovery, exactly as documented:
  GET /points/{lat},{lon}          -> forecast + forecastHourly + forecastGridData URLs
  GET <those URLs>                 -> the actual periods
  GET /alerts/active?point=lat,lon -> CAP alerts for the point

Endpoint evidence: `docs/ENDPOINTS.md#nws` (documented, public).
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date as Date
from datetime import datetime
from zoneinfo import ZoneInfo

from ..core.codes import from_text, merge_conditions
from ..core.models import Alert, Current, Day, GeoPoint, Hour
from ..core.units import beaufort, dew_point_c, f_to_c, mph_to_kmh, wind_direction_compass
from .base import Meta, Provider, ProviderPayload, Section, Unsupported

POINTS = "https://api.weather.gov/points/{lat},{lon}"
ALERTS = "https://api.weather.gov/alerts/active"

US_STATES = {"AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "FL", "GA", "HI", "ID",
             "IL", "IN", "IA", "KS", "KY", "LA", "ME", "MD", "MA", "MI", "MN", "MS",
             "MO", "MT", "NE", "NV", "NH", "NJ", "NM", "NY", "NC", "ND", "OH", "OK",
             "OR", "PA", "RI", "SC", "SD", "TN", "TX", "UT", "VT", "VA", "WA", "WV",
             "WI", "WY", "DC", "PR", "VI", "GU", "AS", "MP"}


def _parse_wind(text: str | None) -> float | None:
    """"10 mph" / "10 to 20 mph" / "5 km/h" -> canonical km/h (upper bound)."""
    if not text:
        return None
    numbers: list[float] = []
    unit = "mph"
    for token in text.replace("–", "-").split():
        cleaned = token.strip(",.;")
        try:
            numbers.append(float(cleaned))
        except ValueError:
            if cleaned.lower() in {"mph", "km/h", "kt", "kts", "kmh"}:
                unit = cleaned.lower()
    if not numbers:
        return None
    value = max(numbers)
    if unit in {"mph"}:
        return mph_to_kmh(value)
    if unit in {"kt", "kts"}:
        return value * 1.852
    return value


def _wind_dir(text: str | None) -> float | None:
    if not text:
        return None
    points = {"N": 0, "NNE": 22.5, "NE": 45, "ENE": 67.5, "E": 90, "ESE": 112.5,
              "SE": 135, "SSE": 157.5, "S": 180, "SSW": 202.5, "SW": 225,
              "WSW": 247.5, "W": 270, "WNW": 292.5, "NW": 315, "NNW": 337.5}
    return points.get(text.strip().upper())


def _temp(period: dict) -> float | None:
    value = period.get("temperature")
    if value is None:
        return None
    return f_to_c(float(value)) if period.get("temperatureUnit") == "F" else float(value)


def _dt(text: str | None) -> datetime | None:
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None


class Nws(Provider):
    meta = Meta(
        id="nws",
        name="NOAA / National Weather Service",
        site="https://www.weather.gov/",
        docs="https://www.weather.gov/documentation/services-web-api",
        attribution="Data from the National Weather Service (public domain)",
        license="Public domain (US Government work)",
        auth="none",
        regions=("us",),
        capabilities=(Section.CURRENT, Section.HOURLY, Section.DAILY, Section.ALERTS),
        weight=1.0,
        rate_limit="~unlimited; asks for a descriptive User-Agent",
        status="stable",
        evidence="observed",
        notes="United States only. The upstream that US resellers re-publish.",
    )

    def covers(self, country_code: str | None) -> bool:
        return (country_code or "").upper() == "US"

    async def _grid(self, loc: GeoPoint) -> dict:
        res = await self.client.get(
            "nws", POINTS.format(lat=round(loc.lat, 4), lon=round(loc.lon, 4)),
            ttl_s=self.settings.ttl_geocode_s, fixture="points",
        )
        data = res.json()
        props = data.get("properties") or {}
        if not props.get("forecastHourly"):
            raise Unsupported("nws: point is outside NWS coverage")
        return props

    async def fetch(self, loc: GeoPoint, want: set[str], *, hours: int,
                    days: int) -> ProviderPayload:
        if not self.covers(loc.country_code) and not (loc.admin1 or "").upper() in US_STATES:
            raise Unsupported("nws: outside the United States")
        payload = self.payload()
        props = await self._grid(loc)
        tz = ZoneInfo(props.get("timeZone") or loc.timezone or "UTC")

        if want & {Section.HOURLY, Section.CURRENT, Section.DAILY}:
            res = await self.client.get("nws", props["forecastHourly"],
                                        ttl_s=self.settings.ttl_hourly_s, fixture="hourly")
            periods = ((res.json().get("properties") or {}).get("periods") or [])
            hourly = self._hourly(periods, tz, loc, hours)
            if Section.HOURLY in want:
                payload.hourly = hourly
                payload.sections.add(Section.HOURLY)
            if Section.CURRENT in want and hourly:
                payload.current = self._current_from_hour(hourly[0], periods[0], props)
                payload.sections.add(Section.CURRENT)
            if Section.DAILY in want:
                payload.daily = self._daily_from_hourly(hourly, tz, days)
                payload.sections.add(Section.DAILY)

        if Section.ALERTS in want:
            res = await self.client.get(
                "nws", ALERTS,
                params={"point": f"{round(loc.lat, 4)},{round(loc.lon, 4)}", "status": "actual",
                        "message_type": "alert"},
                ttl_s=self.settings.ttl_alerts_s, fixture="alerts",
            )
            payload.alerts = self._alerts(res.json())
            payload.sections.add(Section.ALERTS)
        return payload

    # --- parsers -----------------------------------------------------------
    def _hourly(self, periods: list[dict], tz: ZoneInfo, loc: GeoPoint,
                hours: int) -> list[Hour]:
        out: list[Hour] = []
        for period in periods[:hours]:
            when = _dt(period.get("startTime"))
            if when is None:
                continue
            local = when.astimezone(tz)
            temp = _temp(period)
            humidity = period.get("relativeHumidity") or {}
            humidity_value = humidity.get("value") if isinstance(humidity, dict) else humidity
            pop = (period.get("probabilityOfPrecipitation") or {})
            dew = (period.get("dewpoint") or {})
            dew_c = dew.get("value") if isinstance(dew, dict) else None
            out.append(Hour(
                time=local, temp_c=temp,
                dew_point_c=dew_c if dew_c is not None else dew_point_c(temp, humidity_value),
                humidity_pct=float(humidity_value) if humidity_value is not None else None,
                wind_kph=_parse_wind(period.get("windSpeed")),
                wind_gust_kph=_parse_wind(period.get("windGust")),
                wind_dir_deg=_wind_dir(period.get("windDirection")),
                precip_prob_pct=float(pop.get("value")) if pop.get("value") is not None else None,
                condition=self.cond(from_text(period.get("shortForecast")),
                                    raw=period.get("shortForecast"), system="nws_text"),
                is_day=period.get("isDaytime"),
            ))
        return out

    def _current_from_hour(self, hour: Hour, period: dict, props: dict) -> Current:
        return Current(
            time=hour.time, temp_c=hour.temp_c,
            dew_point_c=hour.dew_point_c, humidity_pct=hour.humidity_pct,
            wind_kph=hour.wind_kph, wind_gust_kph=hour.wind_gust_kph,
            wind_dir_deg=hour.wind_dir_deg,
            wind_dir_cardinal=wind_direction_compass(hour.wind_dir_deg),
            wind_beaufort=beaufort(hour.wind_kph),
            condition=hour.condition, is_day=hour.is_day,
            station=(props.get("relativeLocation") or {}).get("properties", {}).get("city"),
            precip_rate_mm_h=None,
        )

    def _daily_from_hourly(self, hourly: list[Hour], tz: ZoneInfo, days: int) -> list[Day]:
        buckets: dict[Date, list[Hour]] = defaultdict(list)
        for hour in hourly:
            buckets[hour.time.date()].append(hour)
        out: list[Day] = []
        for day in sorted(buckets)[:days]:
            rows = buckets[day]
            temps = [h.temp_c for h in rows if h.temp_c is not None]
            winds = [h.wind_kph for h in rows if h.wind_kph is not None]
            pops = [h.precip_prob_pct for h in rows if h.precip_prob_pct is not None]
            hums = [h.humidity_pct for h in rows if h.humidity_pct is not None]
            conditions = [h.condition.code for h in rows if h.condition]
            out.append(Day(
                date=day,
                temp_max_c=round(max(temps), 2) if temps else None,
                temp_min_c=round(min(temps), 2) if temps else None,
                temp_avg_c=round(sum(temps) / len(temps), 2) if temps else None,
                wind_max_kph=round(max(winds), 2) if winds else None,
                precip_prob_pct=round(max(pops), 1) if pops else None,
                humidity_avg_pct=round(sum(hums) / len(hums), 1) if hums else None,
                condition=self.cond(merge_conditions(conditions), system="nws_text")
                if conditions else None,
            ))
        return out

    def _alerts(self, data: dict) -> list[Alert]:
        out: list[Alert] = []
        for feature in (data.get("features") or [])[:50]:
            props = feature.get("properties") or {}
            out.append(Alert(
                id=str(props.get("id") or feature.get("id") or "nws-alert"),
                title=props.get("event") or props.get("headline") or "Weather alert",
                event=props.get("event"),
                severity=(props.get("severity") or "").lower() or None,
                urgency=(props.get("urgency") or "").lower() or None,
                certainty=(props.get("certainty") or "").lower() or None,
                areas=[a for a in [props.get("areaDesc")] if a],
                onset=_dt(props.get("onset")), expires=_dt(props.get("expires")),
                issued=_dt(props.get("sent")),
                description=props.get("description"),
                instruction=props.get("instruction"),
                headline=props.get("headline"),
                sender=props.get("senderName"),
                url=(props.get("@id") if isinstance(props.get("@id"), str) else None),
                source="nws",
            ))
        return out


__all__ = ["Nws"]
