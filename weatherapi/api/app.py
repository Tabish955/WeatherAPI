"""HTTP surface: a small, explicit REST API over the engine.

Design notes
------------
* **One shape for every source.** Clients never learn which publisher a number came
  from unless they read ``sources`` -- and it is always there.
* **Sections are opt-in.** ``/v1/forecast?sections=current,hourly`` skips the work for
  sections you do not want, which also skips the upstream calls.
* **Truth is inspectable.** ``/v1/providers`` publishes the capability matrix,
  ``/v1/consensus`` the merge arithmetic, and ``/v1/raw/{provider}`` the untouched
  provider payload, so every number can be traced back to its origin.
"""

from __future__ import annotations

import time
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from ..core.aggregate import WANT_ALL, Engine
from ..core.config import ROOT, get_settings
from ..core.models import GeoPoint
from ..core.render import render_bundle, render_geo
from ..core.units import UnitSystem
from ..providers.base import Section
from ..providers.registry import BY_ID, PRIORITY, meta_catalogue

VERSION = "0.1.0"
DASHBOARD = ROOT / "web" / "index.html"


@asynccontextmanager
async def lifespan(app: FastAPI):
    engine = Engine()
    app.state.engine = engine
    try:
        yield
    finally:
        await engine.aclose()


app = FastAPI(
    title="WeatherAPI",
    version=VERSION,
    summary="One schema over ten weather publishers, with the disagreements left visible.",
    description=(
        "A normalised weather API that queries AccuWeather, weather.com / Weather "
        "Underground, the Met Office, the BBC, MSN, Yahoo, MET Norway, Open-Meteo and "
        "NOAA/NWS concurrently, merges them field by field, solves astronomy locally, "
        "and reports where the sources disagreed.\n\n"
        "Every value is converted once, at the edge: ask for `units=metric`, "
        "`units=imperial`, or `units=uk` (Celsius with mph, the Met Office convention)."
    ),
    lifespan=lifespan,
)
app.add_middleware(
    CORSMiddleware, allow_origins=["*"], allow_methods=["GET"], allow_headers=["*"],
)


# --- dependency ---------------------------------------------------------------
def engine_of(request: Request) -> Engine:
    return request.app.state.engine


EngineDep = Annotated[Engine, Depends(engine_of)]


# --- shared query parameters --------------------------------------------------
async def resolve(
    engine: Engine,
    q: str | None, lat: float | None, lon: float | None,
    name: str | None, tz: str | None,
) -> GeoPoint:
    try:
        return await engine.resolve_location(query=q, lat=lat, lon=lon, name=name,
                                             timezone_name=tz)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def parse_sections(raw: str | None, default: set[str]) -> set[str]:
    if not raw:
        return set(default)
    mapping = {
        "current": Section.CURRENT, "now": Section.CURRENT,
        "hourly": Section.HOURLY, "daily": Section.DAILY,
        "astro": Section.ASTRO, "sun": Section.ASTRO, "moon": Section.ASTRO,
        "alerts": Section.ALERTS, "air": Section.AIR, "air_quality": Section.AIR,
        "marine": Section.MARINE, "all": None,
    }
    wanted: set[str] = set()
    for token in raw.split(","):
        key = token.strip().lower()
        if not key:
            continue
        if key == "all":
            return set(WANT_ALL) | {Section.MARINE}
        if key not in mapping:
            raise HTTPException(400, f"unknown section {key!r}; use "
                                     "current,hourly,daily,astro,alerts,air,marine,all")
        mapped = mapping[key]
        if mapped:
            wanted.add(mapped)
    return wanted or set(default)


def parse_providers(raw: str | None) -> list[str] | None:
    if not raw:
        return None
    ids = [p.strip() for p in raw.split(",") if p.strip()]
    unknown = [p for p in ids if p not in BY_ID]
    if unknown:
        raise HTTPException(400, f"unknown provider(s): {', '.join(unknown)}")
    return ids


async def bundles(
    engine: Engine,
    q: str | None, lat: float | None, lon: float | None, name: str | None, tz: str | None,
    units: UnitSystem, sections: set[str], hours: int, days: int,
    providers: list[str] | None, include_raw: bool,
):
    started = time.perf_counter()
    location = await resolve(engine, q, lat, lon, name, tz)
    bundle = await engine.bundle(location, want=sections, hours=hours, days=days,
                                 provider_ids=providers, include_raw=include_raw)
    elapsed = (time.perf_counter() - started) * 1000
    rendered = render_bundle(bundle, units, sections)
    rendered["meta"] = {
        "served_in_ms": round(elapsed, 1),
        "sections": sorted(sections),
        "hours": hours,
        "days": days,
        "version": VERSION,
        "offline": get_settings().offline,
    }
    return rendered


CommonQuery = Annotated[str | None, Query(description="Place name, e.g. `Hyderabad, Pakistan`")]
LatQuery = Annotated[float | None, Query(ge=-90, le=90, description="Latitude, decimal degrees")]
LonQuery = Annotated[float | None, Query(ge=-180, le=180, description="Longitude, decimal degrees")]
UnitsQuery = Annotated[str, Query(description="`metric` | `imperial` | `uk` | `scientific`")]
ProvidersQuery = Annotated[str | None, Query(description="Comma-separated provider ids")]
HoursQuery = Annotated[int, Query(ge=1, le=240)]
DaysQuery = Annotated[int, Query(ge=1, le=16)]


def _units(raw: str) -> UnitSystem:
    try:
        return UnitSystem.parse(raw)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


# --- routes -------------------------------------------------------------------
@app.get("/", include_in_schema=False)
async def index(request: Request):
    if DASHBOARD.exists():
        return HTMLResponse(DASHBOARD.read_text(encoding="utf-8"))
    return RedirectResponse("/docs")


@app.get("/dashboard", include_in_schema=False)
async def dashboard():
    return RedirectResponse("/")


@app.get("/v1/health", tags=["meta"])
async def health(engine: EngineDep) -> dict:
    settings = get_settings()
    return {
        "status": "ok",
        "version": VERSION,
        "offline": settings.offline,
        "cache": engine.client.cache.stats(),
        "circuits": engine.client.health()["providers"],
        "metrics": engine.client.cache.metrics(),
        "providers": len(BY_ID),
    }


@app.get("/v1/providers", tags=["meta"])
async def providers(engine: EngineDep) -> dict:
    catalogue = meta_catalogue()
    live = {p.meta.id for p in engine.providers()}
    for row in catalogue:
        row["enabled"] = row["id"] in live
        provider = BY_ID[row["id"]](engine.client, get_settings())
        ok, reason = provider.available()
        row["available"] = ok
        if reason:
            row["unavailable_reason"] = reason
    return {"count": len(catalogue), "providers": catalogue,
            "priority": list(PRIORITY),
            "sections": ["current", "hourly", "daily", "astro", "alerts", "air", "marine"]}


@app.get("/v1/geocode", tags=["meta"])
async def geocode(engine: EngineDep, q: str, limit: int = Query(8, ge=1, le=20)) -> dict:
    results: list[dict] = []
    errors: list[str] = []
    for provider in engine.providers():
        geocoder = getattr(provider, "geocode", None)
        if geocoder is None:
            continue
        try:
            results = [render_geo(point) for point in await geocoder(q, limit=limit)]
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{provider.meta.id}: {exc}")
            continue
        if results:
            return {"query": q, "results": results, "source": provider.meta.id}
    if errors and not results:
        raise HTTPException(502, "; ".join(errors))
    return {"query": q, "results": [], "source": None}


@app.get("/v1/current", tags=["weather"])
async def current(
    engine: EngineDep, q: CommonQuery = None, lat: LatQuery = None, lon: LonQuery = None,
    name: str | None = None, tz: str | None = None, units: UnitsQuery = "metric",
    providers: ProvidersQuery = None, include_raw: bool = False,
) -> dict:
    data = await bundles(engine, q, lat, lon, name, tz, _units(units), {Section.CURRENT},
                         1, 1, parse_providers(providers), include_raw)
    if not data.get("current"):
        raise HTTPException(503, {"message": "no provider returned current conditions",
                                 "warnings": data.get("warnings", [])})
    return data


@app.get("/v1/hourly", tags=["weather"])
async def hourly(
    engine: EngineDep, q: CommonQuery = None, lat: LatQuery = None, lon: LonQuery = None,
    name: str | None = None, tz: str | None = None, units: UnitsQuery = "metric",
    hours: HoursQuery = 48, providers: ProvidersQuery = None,
) -> dict:
    return await bundles(engine, q, lat, lon, name, tz, _units(units), {Section.HOURLY},
                         hours, 2, parse_providers(providers), False)


@app.get("/v1/daily", tags=["weather"])
async def daily(
    engine: EngineDep, q: CommonQuery = None, lat: LatQuery = None, lon: LonQuery = None,
    name: str | None = None, tz: str | None = None, units: UnitsQuery = "metric",
    days: DaysQuery = 10, providers: ProvidersQuery = None,
) -> dict:
    return await bundles(engine, q, lat, lon, name, tz, _units(units),
                         {Section.DAILY, Section.ASTRO}, 24, days,
                         parse_providers(providers), False)


@app.get("/v1/astro", tags=["astronomy"])
async def astro(
    engine: EngineDep, q: CommonQuery = None, lat: LatQuery = None, lon: LonQuery = None,
    name: str | None = None, tz: str | None = None, units: UnitsQuery = "metric",
    days: DaysQuery = 8,
) -> dict:
    return await bundles(engine, q, lat, lon, name, tz, _units(units), {Section.ASTRO},
                         24, days, None, False)


@app.get("/v1/alerts", tags=["weather"])
async def alerts(
    engine: EngineDep, q: CommonQuery = None, lat: LatQuery = None, lon: LonQuery = None,
    name: str | None = None, tz: str | None = None, units: UnitsQuery = "metric",
    providers: ProvidersQuery = None,
) -> dict:
    return await bundles(engine, q, lat, lon, name, tz, _units(units), {Section.ALERTS},
                         1, 1, parse_providers(providers), False)


@app.get("/v1/air", tags=["air"])
async def air(
    engine: EngineDep, q: CommonQuery = None, lat: LatQuery = None, lon: LonQuery = None,
    name: str | None = None, tz: str | None = None, units: UnitsQuery = "metric",
    providers: ProvidersQuery = None,
) -> dict:
    return await bundles(engine, q, lat, lon, name, tz, _units(units), {Section.AIR},
                         1, 1, parse_providers(providers), False)


@app.get("/v1/forecast", tags=["weather"])
async def forecast(
    engine: EngineDep, q: CommonQuery = None, lat: LatQuery = None, lon: LonQuery = None,
    name: str | None = None, tz: str | None = None, units: UnitsQuery = "metric",
    days: DaysQuery = 10, hours: HoursQuery = 48,
    sections: str | None = Query(None, description="current,hourly,daily,astro,alerts,air,marine"),
    providers: ProvidersQuery = None, include_raw: bool = False,
) -> dict:
    wanted = parse_sections(sections, WANT_ALL)
    if "daily" in wanted:
        wanted.add(Section.ASTRO)   # astro is free: solved locally
    return await bundles(engine, q, lat, lon, name, tz, _units(units), wanted, hours, days,
                         parse_providers(providers), include_raw)


@app.get("/v1/aggregate", tags=["weather"])
async def aggregate(
    engine: EngineDep, q: CommonQuery = None, lat: LatQuery = None, lon: LonQuery = None,
    name: str | None = None, tz: str | None = None, units: UnitsQuery = "metric",
    days: DaysQuery = 10, hours: HoursQuery = 48, providers: ProvidersQuery = None,
) -> dict:
    """Forecast plus the merge arithmetic: per-field spread and agreement scores."""
    return await bundles(engine, q, lat, lon, name, tz, _units(units), set(WANT_ALL),
                         hours, days, parse_providers(providers), True)


@app.get("/v1/raw/{provider_id}", tags=["debug"])
async def raw(provider_id: str, engine: EngineDep, q: CommonQuery = None,
              lat: LatQuery = None, lon: LonQuery = None, name: str | None = None,
              tz: str | None = None, days: DaysQuery = 2, hours: HoursQuery = 24) -> dict:
    """One provider's normalised payload, untouched by the merger. For RE work."""
    if provider_id not in BY_ID:
        raise HTTPException(404, f"unknown provider {provider_id!r}")
    location = await resolve(engine, q, lat, lon, name, tz)
    try:
        payload = await engine.raw(provider_id, location, hours=hours, days=days)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, f"{provider_id}: {exc}") from exc
    return {"provider": provider_id, "location": render_geo(location), "payload": payload}


@app.exception_handler(ValueError)
async def value_error_handler(request: Request, exc: ValueError):
    return JSONResponse(status_code=422, content={"detail": str(exc)})
