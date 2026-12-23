"""Met Office (weather.metoffice.gov.uk / DataPoint).

The Met Office's public DataPoint service exposes site-based forecasts and
observations as JSON:

  /public/data/val/wxfcs/all/json/sitelist?key=KEY         every site, GeoJSON-ish
  /public/data/val/wxfcs/all/json/{siteId}?res=3hourly     forecast for one site
  /public/data/val/wxobs/all/json/{siteId}?res=hourly      observations

DataPoint uses single-letter keys because it was designed for 56k modems:
``T`` temperature, ``F`` feels-like, ``S`` wind speed (mph!), ``G`` gust (mph),
``D`` direction, ``H`` humidity, ``P`` pressure, ``V`` visibility, ``W`` weather type,
``U`` UV, ``Pp`` precipitation probability, ``$`` minutes past midnight, plus
``Dm``/``Dn`` day max/min and ``Ws`` wind speed in the daily flavour.

The modern website (weather.metoffice.gov.uk) is a different, non-public API; this
adapter deliberately uses the documented one, and resolves the nearest site itself.

Endpoint evidence: `docs/ENDPOINTS.md#met-office` (documented API; publishable sample
key observed in long-lived clients).
"""

from __future__ import annotations

import math
from datetime import date as Date
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from ..core.codes import from_metoffice
from ..core.models import Current, Day, GeoPoint, Hour
from ..core.tolerant import number, parse_dt, pick
from ..core.units import beaufort, mph_to_kmh
from .base import Meta, Provider, ProviderPayload, Section, Unsupported

BASE = "https://datapoint.metoffice.gov.uk/public/data/val"
SITES = f"{BASE}/wxfcs/all/json/sitelist"
FORECAST = f"{BASE}/wxfcs/all/json/{{site}}"
OBS = f"{BASE}/wxobs/all/json/{{site}}"

# Visibility codes used in DataPoint ("V"): UN, VP, P, M, G, VG, EX.
VISIBILITY_KM = {"UN": None, "VP": 0.5, "P": 2.5, "M": 7.0, "MO": 7.0, "G": 15.0,
                 "GO": 15.0, "VG": 25.0, "EX": 40.0}
COMPASS = {"N": 0, "NNE": 22.5, "NE": 45, "ENE": 67.5, "E": 90, "ESE": 112.5, "SE": 135,
           "SSE": 157.5, "S": 180, "SSW": 202.5, "SW": 225, "WSW": 247.5, "W": 270,
           "WNW": 292.5, "NW": 315, "NNW": 337.5}


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    dlat, dlon = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    a = (math.sin(dlat / 2) ** 2
         + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(dlon / 2) ** 2)
    return 2 * r * math.asin(math.sqrt(a))


class MetOffice(Provider):
    meta = Meta(
        id="metoffice",
        name="Met Office",
        site="https://weather.metoffice.gov.uk/",
        docs="https://www.metoffice.gov.uk/services/data/datapoint",
        attribution="Weather data from the Met Office (DataPoint)",
        license="Met Office DataPoint terms; free key required for volume use",
        auth="publishable_key",
        capabilities=(Section.CURRENT, Section.HOURLY, Section.DAILY),
        weight=0.95,
        regions=("gb", "uk", "global"),
        rate_limit="1000 calls/day per key (DataPoint fair use)",
        status="stable",
        evidence="observed",
        notes="UKMO model. Nearest-site resolution; 3-hourly native resolution.",
    )

    def covers(self, country_code: str | None) -> bool:
        # DataPoint sites are UK-only (a handful of overseas sites exist).
        return (country_code or "").upper() in {"GB", "UK", ""}

    async def _site_id(self, loc: GeoPoint) -> str:
        if "metoffice" in loc.ids:
            return loc.ids["metoffice"]
        res = await self.client.get(
            "metoffice", SITES, params={"key": self.settings.metoffice_key},
            ttl_s=self.settings.ttl_geocode_s, fixture="sitelist")
        data = res.json()
        sites = (((data.get("SiteRep") or {}).get("DV") or {}).get("Location") or {}).get("Location") or []
        best: tuple[float, str] | None = None
        for site in sites:
            lat = number(site.get("latitude") or site.get("lat"))
            lon = number(site.get("longitude") or site.get("lon"))
            if lat is None or lon is None:
                continue
            distance = _haversine_km(loc.lat, loc.lon, lat, lon)
            if best is None or distance < best[0]:
                best = (distance, str(site.get("id")))
        if not best:
            raise Unsupported("metoffice: could not resolve a nearby site")
        loc.ids["metoffice"] = best[1]
        return best[1]

    async def fetch(self, loc: GeoPoint, want: set[str], *, hours: int,
                    days: int) -> ProviderPayload:
        payload = self.payload()
        tz = ZoneInfo(loc.timezone) if loc.timezone else ZoneInfo("Europe/London")
        site = await self._site_id(loc)

        if want & {Section.HOURLY, Section.DAILY}:
            res = await self.client.get(
                "metoffice", FORECAST.format(site=site),
                params={"res": "3hourly", "key": self.settings.metoffice_key},
                ttl_s=self.settings.ttl_hourly_s, fixture="forecast")
            payload.raw_url = str(res.url)
            payload.cached = res.cached
            payload.fixture = res.fixture
            payload.latency_ms = res.elapsed_ms
            location = self._location(res.json())
            if Section.HOURLY in want:
                payload.hourly = self._hourly(location, tz, hours, days)
                payload.sections.add(Section.HOURLY)
            if Section.DAILY in want:
                payload.daily = self._daily(location, tz, days)
                payload.sections.add(Section.DAILY)

        if Section.CURRENT in want:
            try:
                res = await self.client.get(
                    "metoffice", OBS.format(site=site),
                    params={"res": "hourly", "key": self.settings.metoffice_key},
                    ttl_s=self.settings.ttl_current_s, fixture="observation")
                payload.current = self._observation(res.json(), tz)
                payload.sections.add(Section.CURRENT)
            except Exception as exc:  # noqa: BLE001 - observations are optional
                payload.warnings.append(f"observation unavailable: {exc}")
        return payload

    # --- parsers -----------------------------------------------------------
    @staticmethod
    def _location(data: dict) -> dict:
        return (((data.get("SiteRep") or {}).get("DV") or {}).get("Location") or {})

    @staticmethod
    def _periods(location: dict) -> list[dict]:
        periods = location.get("Period") or []
        return [p for p in periods if isinstance(p, dict)]

    def _hourly(self, location: dict, tz: ZoneInfo, hours: int, days: int) -> list[Hour]:
        out: list[Hour] = []
        limit = datetime.now(tz) - timedelta(hours=1)
        stop = datetime.now(tz) + timedelta(days=max(days, 1))
        for period in self._periods(location):
            day = parse_dt(str(period.get("value", "")).replace("Z", "+00:00"), tz)
            if day is None:
                continue
            for rep in (period.get("Rep") or []):
                minutes = number(rep.get("$"))
                if minutes is None:
                    continue
                when = datetime.combine(day.date(), datetime.min.time(), tzinfo=tz) + timedelta(minutes=minutes)
                if when < limit or when > stop:
                    continue
                wind = mph_to_kmh(number(rep.get("S")))
                out.append(Hour(
                    time=when,
                    temp_c=number(rep.get("T")),
                    feels_like_c=number(rep.get("F")),
                    humidity_pct=number(rep.get("H")),
                    wind_kph=wind,
                    wind_gust_kph=mph_to_kmh(number(rep.get("G"))),
                    wind_dir_deg=COMPASS.get(str(rep.get("D", "")).strip().upper()),
                    precip_mm=number(rep.get("R")),
                    precip_prob_pct=number(rep.get("Pp")),
                    visibility_km=VISIBILITY_KM.get(str(rep.get("V", "")).strip().upper()),
                    uv_index=number(rep.get("U")),
                    pressure_hpa=number(rep.get("P")),
                    condition=self.cond(from_metoffice(rep.get("W")), raw=rep.get("W"),
                                        system="metoffice"),
                ))
                if len(out) >= hours:
                    return out
        return out

    def _daily(self, location: dict, tz: ZoneInfo, days: int) -> list[Day]:
        """DataPoint has no daily resource; fold the 3-hourly rows by local date."""
        buckets: dict[Date, list[dict]] = {}
        for period in self._periods(location):
            day = parse_dt(str(period.get("value", "")).replace("Z", "+00:00"), tz)
            if day is None:
                continue
            for rep in (period.get("Rep") or []):
                buckets.setdefault(day.date(), []).append(rep)

        out: list[Day] = []
        for day in sorted(buckets)[:days]:
            rows = buckets[day]
            temps = [number(r.get("T")) for r in rows if number(r.get("T")) is not None]
            feels = [number(r.get("F")) for r in rows if number(r.get("F")) is not None]
            winds = [mph_to_kmh(number(r.get("S"))) for r in rows if number(r.get("S")) is not None]
            gusts = [mph_to_kmh(number(r.get("G"))) for r in rows if number(r.get("G")) is not None]
            humidity = [number(r.get("H")) for r in rows if number(r.get("H")) is not None]
            uv = [number(r.get("U")) or 0 for r in rows]
            precip = [number(r.get("R")) or 0 for r in rows]
            pops = [number(r.get("Pp")) or 0 for r in rows]
            # Midday row is the most representative for a daily headline condition.
            midday = min(rows, key=lambda r: abs((number(r.get("$")) or 720) - 720))
            out.append(Day(
                date=day,
                temp_max_c=round(max(temps), 2) if temps else None,
                temp_min_c=round(min(temps), 2) if temps else None,
                feels_like_max_c=round(max(feels), 2) if feels else None,
                feels_like_min_c=round(min(feels), 2) if feels else None,
                wind_max_kph=round(max(winds), 2) if winds else None,
                wind_gust_kph=round(max(gusts), 2) if gusts else None,
                humidity_avg_pct=round(sum(humidity) / len(humidity), 1) if humidity else None,
                uv_index_max=round(max(uv), 1) if uv else None,
                precip_mm=round(sum(precip), 2) if precip else None,
                precip_prob_pct=round(max(pops), 1) if pops else None,
                condition=self.cond(from_metoffice(midday.get("W")), raw=midday.get("W"),
                                    system="metoffice"),
                condition_text=None,
            ))
        return out

    def _observation(self, data: dict, tz: ZoneInfo) -> Current | None:
        location = self._location(data)
        periods = self._periods(location)
        if not periods:
            return None
        reps = [r for p in periods for r in (p.get("Rep") or [])]
        if not reps:
            return None
        latest = reps[-1]
        wind = mph_to_kmh(number(latest.get("S")))
        return Current(
            time=parse_dt(f"{periods[-1].get('value', '')}".replace("Z", "+00:00"), tz),
            temp_c=number(latest.get("T")),
            feels_like_c=number(latest.get("F")),
            humidity_pct=number(latest.get("H")),
            pressure_hpa=number(latest.get("P")),
            wind_kph=wind,
            wind_gust_kph=mph_to_kmh(number(latest.get("G"))),
            wind_dir_deg=COMPASS.get(str(latest.get("D", "")).strip().upper()),
            wind_dir_cardinal=str(latest.get("D") or "") or None,
            wind_beaufort=beaufort(wind),
            visibility_km=VISIBILITY_KM.get(str(latest.get("V", "")).strip().upper()),
            condition=self.cond(from_metoffice(latest.get("W")), raw=latest.get("W"),
                                system="metoffice"),
            station=str(pick(location, "name") or "") or None,
        )


__all__ = ["MetOffice"]
