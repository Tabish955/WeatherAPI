"""Yahoo Weather (weather.yahoo.com).

An honest entry, because the history matters when you are reverse engineering:

* Yahoo's public **Weather API** (YQL ``select * from weather.forecast``) was shut down
  in January 2019 after the Verizon/Oath transition.
* Its successor, the **Weather RSS / forecastrss** endpoint
  (``weather-ydn-yql.media.yahoo.com/forecastrss``) requires OAuth 1.0a client
  credentials and has itself been unreliable for years.
* The current **weather.yahoo.com** site is a front end whose forecast data is
  licensed from a third party, so scraping it mostly re-derives someone else's
  numbers -- and re-deriving them from a source we already query directly is both
  slower and legally murkier.

So this adapter is deliberately *inactive by default*: it reports its real state
instead of pretending. Give it ``YAHOO_CLIENT_ID`` / ``YAHOO_CLIENT_SECRET`` and the
RSS path below will be attempted; otherwise the aggregator records a clean
"unavailable" and moves on.

Endpoint evidence: `docs/ENDPOINTS.md#yahoo-weather` (documented retirement; RSS
endpoint observed in archived clients).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import time
import urllib.parse
import uuid
from datetime import datetime
from zoneinfo import ZoneInfo

from ..core.codes import from_text
from ..core.models import Day, GeoPoint
from ..core.tolerant import number, parse_dt, pick
from ..core.units import f_to_c
from .base import Meta, Provider, ProviderPayload, Section, Unsupported

RSS = "https://weather-ydn-yql.media.yahoo.com/forecastrss"


def _oauth1_header(url: str, params: dict[str, str], consumer_key: str,
                   consumer_secret: str) -> str:
    """Minimal OAuth 1.0a HMAC-SHA1 header -- Yahoo signed every request this way."""
    oauth = {
        "oauth_consumer_key": consumer_key,
        "oauth_nonce": uuid.uuid4().hex,
        "oauth_signature_method": "HMAC-SHA1",
        "oauth_timestamp": str(int(time.time())),
        "oauth_version": "1.0",
    }
    payload = {**params, **oauth}
    encoded = "&".join(f"{urllib.parse.quote(k, safe='~')}={urllib.parse.quote(str(v), safe='~')}"
                       for k, v in sorted(payload.items()))
    base = "&".join(["GET", urllib.parse.quote(url, safe="~"),
                     urllib.parse.quote(encoded, safe="~")])
    key = f"{urllib.parse.quote(consumer_secret, safe='~')}&"
    signature = base64.b64encode(hmac.new(key.encode(), base.encode(), hashlib.sha1).digest()).decode()
    oauth["oauth_signature"] = signature
    return "OAuth " + ", ".join(f'{urllib.parse.quote(k, safe="~")}="{urllib.parse.quote(str(v), safe="~")}"'
                                for k, v in oauth.items())


class Yahoo(Provider):
    meta = Meta(
        id="yahoo",
        name="Yahoo Weather",
        site="https://weather.yahoo.com/",
        docs="https://developer.yahoo.com/weather/",
        attribution="Weather data from Yahoo Weather",
        license="Yahoo terms; public API retired 2019",
        auth="api_key",
        capabilities=(Section.HOURLY, Section.DAILY),
        weight=0.5,
        rate_limit="n/a - requires OAuth 1.0a credentials",
        status="degraded",
        evidence="observed",
        notes="Public API retired Jan 2019; site data is licensed from a third party. "
              "Enable only with YAHOO_CLIENT_ID/SECRET.",
    )

    def available(self) -> tuple[bool, str | None]:
        if os.getenv("YAHOO_CLIENT_ID") and os.getenv("YAHOO_CLIENT_SECRET"):
            return True, None
        return False, ("yahoo: no credentials (public API retired 2019); "
                       "set YAHOO_CLIENT_ID and YAHOO_CLIENT_SECRET to try the RSS path")

    async def fetch(self, loc: GeoPoint, want: set[str], *, hours: int,
                    days: int) -> ProviderPayload:
        key = os.getenv("YAHOO_CLIENT_ID", "")
        secret = os.getenv("YAHOO_CLIENT_SECRET", "")
        if not key or not secret:
            raise Unsupported(self.available()[1] or "yahoo unavailable")
        params = {"p": f"{round(loc.lat, 3)},{round(loc.lon, 3)}", "u": "c", "format": "json"}
        res = await self.client.get(
            "yahoo", RSS, params=params,
            headers={"Authorization": _oauth1_header(RSS, params, key, secret)},
            ttl_s=self.settings.ttl_hourly_s, fixture="rss")
        payload = self.payload()
        payload.raw_url = str(res.url)
        payload.cached = res.cached
        payload.fixture = res.fixture
        payload.latency_ms = res.elapsed_ms
        tz = ZoneInfo(loc.timezone) if loc.timezone else ZoneInfo("UTC")
        data = res.json()
        channel = pick(pick(data, "query") or data, "results", "channel") or data
        forecast = channel.get("channel", channel)
        items = list_of(clip(pick(forecast, "item") or forecast))
        if Section.DAILY in want:
            payload.daily = [self._day(row, tz) for row in items][:days]
            payload.sections.add(Section.DAILY)
        return payload

    def _day(self, row: dict, tz: ZoneInfo) -> Day:
        return Day(
            date=(parse_dt(pick(row, "date"), tz) or datetime.now(tz)).date(),
            temp_max_c=f_to_c(number(pick(row, "high"))),
            temp_min_c=f_to_c(number(pick(row, "low"))),
            condition=self.cond(from_text(pick(row, "text")), raw=pick(row, "text"),
                                system="yahoo_text"),
            condition_text=pick(row, "text"),
        )


def clip(value) -> dict:
    return value if isinstance(value, dict) else {}


def list_of(value) -> list[dict]:
    if isinstance(value, list):
        return [v for v in value if isinstance(v, dict)]
    if isinstance(value, dict):
        return [value]
    return []


__all__ = ["Yahoo"]
