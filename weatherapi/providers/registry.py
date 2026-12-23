"""The provider catalogue.

One import point for every adapter, plus the metadata the API publishes at
``/v1/providers``. Selection order is a policy, not a hard dependency chain: the
aggregator asks every eligible provider in parallel and merges.
"""

from __future__ import annotations

from typing import Iterable

from ..core.config import Settings, get_settings
from ..core.http import HttpClient
from .base import Meta, Provider, Section

# Imported lazily-by-name to keep optional extras (and their quirks) isolated.
from . import (accuweather, bbc, met_no, metoffice, msn, nws, open_meteo,
               timeanddate, weather_com, yahoo)

CLASSES: tuple[type[Provider], ...] = (
    open_meteo.OpenMeteo,
    met_no.MetNo,
    weather_com.WeatherCom,
    nws.Nws,
    msn.Msn,
    bbc.Bbc,
    metoffice.MetOffice,
    accuweather.AccuWeather,
    yahoo.Yahoo,
    timeanddate.TimeAndDate,
)

BY_ID: dict[str, type[Provider]] = {cls.meta.id: cls for cls in CLASSES}

# Fallback order for gap-filling: earlier entries win when a field is missing elsewhere.
PRIORITY: tuple[str, ...] = (
    "nws", "met_no", "open_meteo", "metoffice", "weather_com", "bbc", "accuweather",
    "msn", "yahoo", "timeanddate",
)


def meta_catalogue() -> list[dict]:
    out = []
    for cls in CLASSES:
        m: Meta = cls.meta
        out.append({
            "id": m.id, "name": m.name, "site": m.site, "docs": m.docs,
            "auth": m.auth, "license": m.license, "attribution": m.attribution,
            "regions": list(m.regions), "capabilities": list(m.capabilities),
            "weight": m.weight, "rate_limit": m.rate_limit, "status": m.status,
            "notes": m.notes, "evidence": m.evidence,
            "priority": PRIORITY.index(m.id) if m.id in PRIORITY else 99,
        })
    return out


def build_providers(client: HttpClient, settings: Settings | None = None,
                    only: Iterable[str] | None = None) -> list[Provider]:
    settings = settings or get_settings()
    wanted = [p for p in (only or settings.enabled_providers or settings.default_providers) if p]
    if any(w.lower() == "all" for w in wanted):
        wanted = list(PRIORITY)
    unknown = [w for w in wanted if w not in BY_ID]
    if unknown:
        raise ValueError(f"unknown provider(s): {', '.join(unknown)}; "
                         f"known: {', '.join(sorted(BY_ID))}")
    providers: list[Provider] = []
    for pid in wanted:
        cls = BY_ID[pid]
        provider = cls(client, settings)
        ok, _reason = provider.available()
        if ok:
            providers.append(provider)
    return providers


def supports(section: str) -> list[str]:
    return [pid for pid, cls in BY_ID.items() if section in cls.meta.capabilities]


__all__ = ["CLASSES", "BY_ID", "PRIORITY", "build_providers", "meta_catalogue", "supports", "Section"]
