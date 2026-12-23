"""weather.com and Weather Underground (IBM/The Weather Company) -- the same backend.

weather.com and wunderground.com are two faces of one API host, ``api.weather.com``,
which their own web clients call directly with a shared, published application key
(no user login, no OAuth). Endpoint family used here:

  /v3/wx/observations/current      current conditions
  /v3/wx/forecast/hourly/2day      hourly, 2 days
  /v3/wx/forecast/daily/10day     daily, up to 15 days
  /v3/wx/forecast/daily/15day     extended
  /v3/alerts/headlines            alert headlines for a point
  /v2/pws/observations/current    Weather Underground personal weather station

The responses are *column-oriented*: parallel arrays (``temperatureMax``,
``iconCode``, ``validTimeLocal``...) rather than a list of objects. The index in one
array is the same day/hour as the same index in the others -- which is fast to parse
and easy to get subtly wrong.

Endpoint evidence: `docs/ENDPOINTS.md#weathercom--wunderground` (publishable key,
observed in vendor JavaScript and in a decade of third-party clients).
"""

from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from ..core.codes import Condition, from_text, from_weather_com
from ..core.models import Alert, Current, Day, GeoPoint, Hour
from ..core.tolerant import columns, list_of_dicts, number, parse_dt, pick
from ..core.units import beaufort, dew_point_c, wind_direction_compass
from .base import Meta, Provider, ProviderPayload, Section

HOST = "https://api.weather.com"
CURRENT = f"{HOST}/v3/wx/observations/current"
HOURLY = f"{HOST}/v3/wx/forecast/hourly/2day"
DAILY = f"{HOST}/v3/wx/forecast/daily/{{days}}day"
ALERTS = f"{HOST}/v3/alerts/headlines"
PWS = f"{HOST}/v2/pws/observations/current"


def _at(series: list, index: int):
    return series[index] if 0 <= index < len(series) else None


class WeatherCom(Provider):
    meta = Meta(
        id="weather_com",
        name="weather.com / Weather Underground",
        site="https://weather.com/",
        docs="https://weather.com/swagger-docs/ui/sun/v3/sunV3WxForecastDaily10day.json",
        attribution="Weather data from The Weather Company (weather.com / wunderground.com)",
        license="Vendor terms; personal/non-commercial use of the web API",
        auth="publishable_key",
        capabilities=(Section.CURRENT, Section.HOURLY, Section.DAILY, Section.ALERTS),
        weight=0.9,
        rate_limit="~500 calls/day per key on the public tier",
        status="stable",
        evidence="observed",
        notes="Column-oriented payloads. Same host serves WU personal stations (PWS).",
    )

    async def fetch(self, loc: GeoPoint, want: set[str], *, hours: int,
                    days: int) -> ProviderPayload:
        payload = self.payload()
        tz = ZoneInfo(loc.timezone) if loc.timezone else ZoneInfo("UTC")
        geocode = f"{round(loc.lat, 4)},{round(loc.lon, 4)}"
        common = {"geocode": geocode, "format": "json", "units": "m",
                  "language": "en-US", "apiKey": self.settings.weather_com_key}

        if Section.CURRENT in want:
            res = await self.client.get("weather_com", CURRENT, params=common,
                                        ttl_s=self.settings.ttl_current_s, fixture="current")
            payload.raw_url = str(res.url)
            payload.cached = res.cached
            payload.fixture = res.fixture
            payload.latency_ms = res.elapsed_ms
            payload.current = self._current(res.json(), tz)
            payload.sections.add(Section.CURRENT)

        if Section.HOURLY in want:
            res = await self.client.get("weather_com", HOURLY, params=common,
                                        ttl_s=self.settings.ttl_hourly_s, fixture="hourly")
            payload.hourly = self._hourly(res.json(), tz, hours)
            payload.sections.add(Section.HOURLY)

        if Section.DAILY in want:
            url = DAILY.format(days=max(3, min(days, 15)))
            res = await self.client.get("weather_com", url, params=common,
                                        ttl_s=self.settings.ttl_daily_s, fixture="daily")
            payload.daily = self._daily(res.json(), tz, days)
            payload.sections.add(Section.DAILY)

        if Section.ALERTS in want:
            try:
                res = await self.client.get(
                    "weather_com", ALERTS,
                    params={"geocode": geocode, "format": "json", "language": "en-US",
                            "apiKey": self.settings.weather_com_key},
                    ttl_s=self.settings.ttl_alerts_s, fixture="alerts")
                payload.alerts = self._alerts(res.json())
                payload.sections.add(Section.ALERTS)
            except Exception as exc:  # noqa: BLE001 - alerts are best-effort
                payload.warnings.append(f"alerts unavailable: {exc}")
        return payload

    # --- parsers -----------------------------------------------------------
    def _current(self, data: dict, tz: ZoneInfo) -> Current:
        temp = number(pick(data, "temperature", "temp"))
        humidity = number(pick(data, "humidity", "relativeHumidity"))
        wind = number(pick(data, "windSpeed"))
        icon = number(pick(data, "iconCode", "wxIcon"))
        phrase = pick(data, "wxPhraseLong", "wxPhraseShort", "phrase")
        code = from_weather_com(icon) if icon is not None else Condition.UNKNOWN
        if code is Condition.UNKNOWN:
            code = from_text(phrase)
        return Current(
            time=parse_dt(pick(data, "observationTimeUtc", "observationTimeLocal"), tz),
            temp_c=temp,
            feels_like_c=number(pick(data, "temperatureFeelsLike", "feelsLike")),
            dew_point_c=number(pick(data, "dewPoint")) or dew_point_c(temp, humidity),
            humidity_pct=humidity,
            pressure_hpa=number(pick(data, "pressureMeanSeaLevel", "pressure")),
            pressure_trend=pick(data, "pressureTendencyTrend", "pressureTendency"),
            wind_kph=wind,
            wind_gust_kph=number(pick(data, "windGust")),
            wind_dir_deg=number(pick(data, "windDirection")),
            wind_dir_cardinal=wind_direction_compass(number(pick(data, "windDirection"))),
            wind_beaufort=beaufort(wind),
            cloud_cover_pct=number(pick(data, "cloudCover")),
            visibility_km=number(pick(data, "visibility")),
            uv_index=number(pick(data, "uvIndex")),
            precip_mm=number(pick(data, "precip1Hour", "precipHour")),
            precip_rate_mm_h=number(pick(data, "precipRate")),
            condition=self.cond(code, raw=icon or phrase, system="weather_com"),
            is_day=(number(pick(data, "dayOrNight")) or 0) == 1 if pick(data, "dayOrNight") else None,
        )

    def _hourly(self, data: dict, tz: ZoneInfo, hours: int) -> list[Hour]:
        times = [parse_dt(v, tz) for v in (pick(data, "validTimeLocal", "validTimeUtc") or [])]
        temps = columns(data, "temperature", "temperatureDegrees")
        feels = columns(data, "temperatureFeelsLike", "temperatureDewPoint")
        humidity = columns(data, "relativeHumidity", "humidity")
        wind = columns(data, "windSpeed")
        gust = columns(data, "windGust")
        wind_dir = columns(data, "windDirection")
        clouds = columns(data, "cloudCover")
        uv = columns(data, "uvIndex")
        precip = columns(data, "qpf")
        pop = columns(data, "precipChance")
        icons = columns(data, "iconCode")
        phrases = pick(data, "wxPhraseLong", "phrase") or []
        visibility = columns(data, "visibility")
        pressure = columns(data, "pressureMeanSeaLevel")
        thunder = columns(data, "thunderIndex")

        out: list[Hour] = []
        now = datetime.now(tz) - timedelta(hours=1)
        for i, when in enumerate(times):
            if when is None or when < now:
                continue
            icon = _at(icons, i)
            phrase = _at(phrases, i)
            code = from_weather_com(icon) if icon is not None else Condition.UNKNOWN
            if code is Condition.UNKNOWN and phrase:
                code = from_text(phrase)
            out.append(Hour(
                time=when, temp_c=_at(temps, i), feels_like_c=_at(feels, i),
                humidity_pct=_at(humidity, i),
                dew_point_c=dew_point_c(_at(temps, i), _at(humidity, i)),
                pressure_hpa=_at(pressure, i),
                wind_kph=_at(wind, i), wind_gust_kph=_at(gust, i), wind_dir_deg=_at(wind_dir, i),
                cloud_cover_pct=_at(clouds, i), uv_index=_at(uv, i),
                visibility_km=_at(visibility, i),
                precip_mm=_at(precip, i), precip_prob_pct=_at(pop, i),
                thunder_prob_pct=_at(thunder, i),
                condition=self.cond(code, raw=icon if icon is not None else phrase,
                                    system="weather_com"),
            ))
            if len(out) >= hours:
                break
        return out

    def _daily(self, data: dict, tz: ZoneInfo, days: int) -> list[Day]:
        times = [parse_dt(v, tz) for v in (pick(data, "validTimeLocal", "validTimeUtc") or [])]
        tmax = columns(data, "temperatureMax", "calendarDayTemperatureMax")
        tmin = columns(data, "temperatureMin", "calendarDayTemperatureMin")
        icons = columns(data, "iconCode")
        narratives = pick(data, "narrative", "wxPhraseLong") or []
        qpf = columns(data, "qpf", "precipTotal")
        snow = columns(data, "snowQpf")
        pop = columns(data, "precipChance")
        wind = columns(data, "windSpeed")
        gust = columns(data, "windGust")
        wind_dir = columns(data, "windDirection")
        humidity = columns(data, "relativeHumidity")
        uv = columns(data, "uvIndex")
        sunrise = pick(data, "sunriseTimeLocal") or []
        sunset = pick(data, "sunsetTimeLocal") or []
        phrase = pick(data, "phrase") or []

        out: list[Day] = []
        for i, when in enumerate(times[:days]):
            icon = _at(icons, i)
            text = _at(narratives, i) or _at(phrase, i)
            code = from_weather_com(icon) if icon is not None else Condition.UNKNOWN
            if code is Condition.UNKNOWN and text:
                code = from_text(text)
            out.append(Day(
                date=when.date(),
                temp_max_c=_at(tmax, i), temp_min_c=_at(tmin, i),
                condition=self.cond(code, raw=icon if icon is not None else text,
                                    system="weather_com"),
                condition_text=text if isinstance(text, str) else None,
                sunrise=parse_dt(_at(sunrise, i), tz),
                sunset=parse_dt(_at(sunset, i), tz),
                precip_mm=_at(qpf, i),
                snow_mm=(_at(snow, i) or 0) * 25.4 if _at(snow, i) is not None else None,
                precip_prob_pct=_at(pop, i),
                wind_max_kph=_at(wind, i), wind_gust_kph=_at(gust, i),
                wind_dir_deg=_at(wind_dir, i),
                humidity_avg_pct=_at(humidity, i),
                uv_index_max=_at(uv, i),
            ))
        return out

    def _alerts(self, data) -> list[Alert]:
        rows = data if isinstance(data, list) else list_of_dicts(data, "alerts", "alertHeadlines")
        out: list[Alert] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            title = pick(row, "eventDescription", "headlineText", "title")
            if not title:
                continue
            out.append(Alert(
                id=str(pick(row, "detailKey", "alertId", "id") or f"weather_com-{len(out)}"),
                title=str(title),
                event=str(pick(row, "eventDescription", "phenomena") or title),
                severity=str(pick(row, "severityCode", "severity") or "").lower() or None,
                areas=[a for a in [pick(row, "areaName", "area")] if a],
                onset=parse_dt(pick(row, "onsetTimeLocal", "onsetTimeUtc")),
                expires=parse_dt(pick(row, "expireTimeLocal", "expireTimeUtc")),
                issued=parse_dt(pick(row, "issueTimeLocal", "issueTimeUtc")),
                description=pick(row, "headlineText", "description"),
                source="weather_com",
            ))
        return out

    # --- Weather Underground personal stations -----------------------------
    async def pws_observation(self, station_id: str) -> Current | None:
        """Hyperlocal truth from a neighbour's rooftop station, when one exists."""
        res = await self.client.get(
            "weather_com", PWS,
            params={"stationId": station_id, "format": "json", "units": "m",
                    "numericPrecision": "decimal", "apiKey": self.settings.weather_com_key},
            ttl_s=300, fixture="pws")
        rows = (res.json() or {}).get("observations") or []
        if not rows:
            return None
        row = rows[0]
        metric = pick(row, "metric") or {}
        temp = number(pick(metric, "temp")) or None
        return Current(
            time=parse_dt(pick(row, "obsTimeUtc")),
            temp_c=temp,
            feels_like_c=number(pick(metric, "heatIndex")) or number(pick(metric, "windChill")),
            dew_point_c=number(pick(metric, "dewpt")),
            humidity_pct=number(pick(row, "humidity")),
            pressure_hpa=number(pick(metric, "pressure")),
            wind_kph=number(pick(metric, "windSpeed")),
            wind_gust_kph=number(pick(metric, "windGust")),
            wind_dir_deg=number(pick(row, "winddir")),
            precip_rate_mm_h=number(pick(metric, "precipRate")),
            precip_mm=number(pick(metric, "precipTotal")),
            uv_index=number(pick(row, "uv")),
            station=str(pick(row, "stationID") or station_id),
        )


__all__ = ["WeatherCom"]
