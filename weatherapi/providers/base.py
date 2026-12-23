"""Provider contract.

A provider is a translator, not a decision-maker. It receives a resolved place, asks
upstream for the sections it can supply, and returns canonical models. All judgement
(which provider to trust, how to merge, what to do when they disagree) lives in
:mod:`weatherapi.core.aggregate`.

Adding a source is deliberately boring: subclass :class:`Provider`, declare
:class:`Meta`, implement ``fetch``, point at a section, write a fixture.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Iterable

from ..core.codes import Condition
from ..core.config import Settings, get_settings
from ..core.http import HttpClient, Unsupported, UpstreamError
from ..core.models import (AirQuality, Alert, Astro, Current, Day, GeoPoint, Hour,
                          Marine, ProviderRef)


class Section:
    CURRENT = "current"
    HOURLY = "hourly"
    DAILY = "daily"
    ASTRO = "astro"
    ALERTS = "alerts"
    AIR = "air"
    MARINE = "marine"
    GEOCODE = "geocode"

    ALL = (CURRENT, HOURLY, DAILY, ASTRO, ALERTS, AIR, MARINE, GEOCODE)


@dataclass
class Meta:
    id: str
    name: str                       # the site/brand a human recognises
    site: str                       # homepage
    attribution: str                # required credit line
    docs: str | None = None
    license: str | None = None
    auth: str = "none"              # none | publishable_key | api_key
    regions: tuple[str, ...] = ("global",)
    capabilities: tuple[str, ...] = ()
    weight: float = 0.8             # trust multiplier used when merging
    rate_limit: str | None = None
    status: str = "stable"          # stable | experimental | degraded
    notes: str = ""
    evidence: str = "observed"      # observed | derived | inferred (see docs/ENDPOINTS.md)


@dataclass
class ProviderPayload:
    provider: str
    current: Current | None = None
    hourly: list[Hour] = field(default_factory=list)
    daily: list[Day] = field(default_factory=list)
    astro: list[Astro] = field(default_factory=list)
    alerts: list[Alert] = field(default_factory=list)
    air_quality: AirQuality | None = None
    marine: Marine | None = None
    sections: set[str] = field(default_factory=set)
    warnings: list[str] = field(default_factory=list)
    latency_ms: float | None = None
    raw_url: str | None = None
    cached: bool = False
    fixture: bool = False

    def has_anything(self) -> bool:
        return any([self.current, self.hourly, self.daily, self.astro, self.alerts,
                    self.air_quality, self.marine])


class Provider:
    meta: Meta

    def __init__(self, client: HttpClient, settings: Settings | None = None):
        self.client = client
        self.settings = settings or get_settings()

    # --- capability helpers ------------------------------------------------
    def supports(self, section: str) -> bool:
        return section in self.meta.capabilities

    def covers(self, country_code: str | None) -> bool:
        if "global" in self.meta.regions:
            return True
        return (country_code or "").lower() in {r.lower() for r in self.meta.regions}

    def available(self) -> tuple[bool, str | None]:
        """Override when a provider needs credentials. Returns (ok, reason)."""
        return True, None

    def ref(self, ok: bool = True, error: str | None = None, latency_ms: float | None = None,
            cached: bool = False, sections: Iterable[str] = (),
            fixture: bool = False) -> ProviderRef:
        return ProviderRef(
            id=self.meta.id, name=self.meta.name, url=self.meta.site,
            attribution=self.meta.attribution, license=self.meta.license,
            fetched_at=datetime.now(timezone.utc), latency_ms=latency_ms,
            ok=ok, error=error, cached=cached, fixture=fixture,
            sections=sorted(set(sections)),
        )

    # --- contract ----------------------------------------------------------
    async def resolve(self, loc: GeoPoint) -> dict[str, str]:
        """Return provider-specific ids for this place (``{"accuweather": "328328"}``)."""
        return {}

    async def fetch(self, loc: GeoPoint, want: set[str], *, hours: int,
                    days: int) -> ProviderPayload:
        raise NotImplementedError

    # --- small utilities ---------------------------------------------------
    @staticmethod
    def cond(code: Condition, raw=None, system: str | None = None):
        from ..core.models import ConditionInfo
        return ConditionInfo.make(code, raw=raw, system=system)

    def payload(self) -> ProviderPayload:
        return ProviderPayload(provider=self.meta.id)


__all__ = ["Provider", "Meta", "ProviderPayload", "Section", "Unsupported", "UpstreamError"]
