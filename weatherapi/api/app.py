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

from fastapi import Body, Depends, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from ..core.aggregate import WANT_ALL, Engine, astro_range
from ..core.astro import resolve_tz
from ..core.config import ROOT, get_settings
from ..core.mirror import MirrorClient
from ..core.models import GeoPoint
from ..core.render import render_astro, render_bundle, render_day, render_geo, render_hour
from ..core.units import UnitSystem
from ..providers.base import Section
from ..providers.registry import BY_ID, PRIORITY, meta_catalogue
from ..providers.open_meteo import ARCHIVE as OPEN_METEO_ARCHIVE, OpenMeteo

VERSION = "0.2.0"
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
    summary="Open-Meteo by default; ten publishers and a consensus report when you want them.",
    description=(
        "Runs with no keys and no configuration: Open-Meteo supplies current conditions, "
        "hourly and daily forecasts, air quality, marine, geocoding and reanalysis "
        "history, and the sun and moon are solved in-process.\n\n"
        "Set `WEATHERAPI_PROVIDERS=all` to query AccuWeather, weather.com / Weather "
        "Underground, the Met Office, the BBC, MSN, Yahoo, MET Norway and NOAA/NWS as "
        "well -- merged field by field, with a per-field spread/agreement report and the "
        "disagreements left visible rather than averaged away.\n\n"
        "Every value is converted once, at the edge: ask for `units=metric`, "
        "`units=imperial`, `units=uk` (Celsius with mph, the Met Office convention) or "
        "`units=scientific` (m/s)."
    ),
    lifespan=lifespan,
)
# Public, read-only, keyless: any origin may call it, and a browser preflight must
# succeed for a website that posts to /v1/mirror from its own origin.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["*"],
    expose_headers=["x-request-id", "server-timing"],
    max_age=86400,
)


# --- dependency ---------------------------------------------------------------
def engine_of(request: Request) -> Engine:
    engine = getattr(request.app.state, "engine", None)
    if engine is None:
        # Some runtimes invoke the ASGI app without running lifespan; do not 500 for that.
        engine = Engine()
        request.app.state.engine = engine
    return engine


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
_FALLBACK_HTML = """<!doctype html><meta charset="utf-8"><title>WeatherAPI</title>
<style>body{{font:15px/1.6 system-ui,sans-serif;max-width:38rem;margin:12vh auto;padding:0 1.5rem;
background:#0b0f18;color:#e8eef8}}a{{color:#54d1ff}}code{{background:#141b28;padding:.15em .4em;
border-radius:4px}}</style>
<h1>WeatherAPI</h1>
<p>The API is running. The bundled dashboard was not included in this deployment, so
this is the plain landing page.</p>
<ul>
  <li><a href="/docs">Interactive API docs</a></li>
  <li><a href="/openapi.json">OpenAPI schema</a></li>
  <li><a href="/v1/forecast?q=Hyderabad, Pakistan">Example forecast</a></li>
</ul>
<p>Call <code>/v1/current?q=City</code> or <code>/v1/forecast?q=City&amp;days=7</code>.</p>
"""


@app.get("/", include_in_schema=False)
async def index(request: Request):
    if DASHBOARD.exists():
        return HTMLResponse(DASHBOARD.read_text(encoding="utf-8"))
    return HTMLResponse(_FALLBACK_HTML)


@app.get("/dashboard", include_in_schema=False)
async def dashboard():
    return RedirectResponse("/")


@app.get("/widget.js", include_in_schema=False)
async def widget():
    """Drop-in card for embedding on any page: <script src=\"...\" data-city=\"...\">"""
    path = ROOT / "web" / "widget.js"
    if not path.exists():
        raise HTTPException(404, "widget not bundled in this deployment")
    return Response(path.read_text(encoding="utf-8"),
                    media_type="application/javascript",
                    headers={"Cache-Control": "public, max-age=3600"})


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
    return {
        "count": len(catalogue),
        "providers": catalogue,
        "enabled": sorted(live),
        "priority": list(PRIORITY),
        "sections": ["current", "hourly", "daily", "astro", "alerts", "air", "marine"],
        "hint": ("Only enabled providers are queried. Open-Meteo needs no key and is on "
                 "by default; set WEATHERAPI_PROVIDERS=all (or a comma-separated list) "
                 "to add the rest."),
    }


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


@app.get("/v1/plan/{provider_id}", tags=["meta"])
async def plan(provider_id: str, engine: EngineDep, q: CommonQuery = None,
               lat: LatQuery = None, lon: LonQuery = None, name: str | None = None,
               tz: str | None = None, days: DaysQuery = 7,
               sections: str | None = Query(None, description="which slots to plan")) -> dict:
    """The upstream URLs this request *would* fetch.

    Pair with ``POST /v1/mirror``: a caller that can reach the network fetches these
    URLs and posts the bodies back, and the server parses them with its normal adapter.
    """
    if provider_id not in BY_ID:
        raise HTTPException(404, f"unknown provider {provider_id!r}")
    provider = BY_ID[provider_id](engine.client, get_settings())
    plan_fn = getattr(provider, "plan", None)
    if plan_fn is None:
        raise HTTPException(501, f"{provider_id} cannot plan requests; it scrapes or "
                                 "needs credentials, so there is no single URL to fetch")
    location = await resolve(engine, q, lat, lon, name, tz)
    wanted = parse_sections(sections, {Section.CURRENT, Section.HOURLY, Section.DAILY,
                                       Section.ASTRO})
    return {
        "provider": provider_id,
        "location": render_geo(location),
        # Ready to POST straight back to /v1/mirror as body.location.
        "point": {"name": location.name, "lat": location.lat, "lon": location.lon,
                  "timezone": location.timezone, "country": location.country,
                  "country_code": location.country_code, "admin1": location.admin1,
                  "admin2": location.admin2, "elevation_m": location.elevation_m,
                  "population": location.population},
        "urls": plan_fn(location, wanted, days=days),
    }


@app.post("/v1/mirror", tags=["meta"])
async def mirror(payload: dict = Body(...)) -> dict:
    """Run a normal request over bodies the caller fetched.

    Body::

        {"location": {"name": "Hyderabad", "lat": 17.38, "lon": 78.46,
                      "timezone": "Asia/Kolkata", "country_code": "IN"},
         "responses": {"forecast": {...}, "air": {...}},
         "units": "metric", "days": 7, "hours": 24, "sections": "current,hourly,daily,astro"}

    ``responses`` is keyed by the slot names from ``/v1/plan``. Parsing, merging and
    rendering are the production code paths; only the socket is supplied by the caller.
    """
    raw_location = payload.get("location") or {}
    if not isinstance(raw_location, dict) or "lat" not in raw_location or "lon" not in raw_location:
        raise HTTPException(422, "body.location needs `lat` and `lon`")
    fields = GeoPoint.model_fields
    location = GeoPoint(**{k: v for k, v in raw_location.items() if k in fields})
    responses = payload.get("responses")
    if not isinstance(responses, dict) or not responses:
        raise HTTPException(422, "body.responses must be an object of slot -> upstream body")

    settings = get_settings()
    client = MirrorClient(responses, settings=settings)
    engine = Engine(client=client, settings=settings)
    sections = parse_sections(payload.get("sections"), set(WANT_ALL))
    days = int(payload.get("days") or 7)
    hours = int(payload.get("hours") or 24)
    units = _units(str(payload.get("units") or "metric"))
    try:
        bundle = await engine.bundle(location, want=sections, hours=hours, days=days)
    finally:
        await engine.aclose()
    bundle.warnings.append(
        "payloads supplied by the caller via /v1/mirror; parsed by the normal adapter")
    rendered = render_bundle(bundle, units, sections)
    rendered["meta"] = {"transport": "mirror", "slots_used": sorted(client.used),
                        "sections": sorted(sections), "hours": hours, "days": days,
                        "version": VERSION, "offline": settings.offline}
    return rendered


@app.get("/v1/history", tags=["weather"])
async def history(
    engine: EngineDep, q: CommonQuery = None, lat: LatQuery = None, lon: LonQuery = None,
    name: str | None = None, tz: str | None = None, units: UnitsQuery = "metric",
    start: str | None = Query(None, description="YYYY-MM-DD, default 7 days ago"),
    end: str | None = Query(None, description="YYYY-MM-DD, default yesterday"),
    include: str | None = Query(None, description="any of: hourly,astro"),
) -> dict:
    """Observed past weather from Open-Meteo's archive (ERA5 and national reanalyses).

    The archive lags the present by roughly five days; ask for recent dates and the
    upstream will refuse them rather than inventing numbers.
    """
    from datetime import date as Date
    from datetime import timedelta

    location = await resolve(engine, q, lat, lon, name, tz)
    today = Date.today()
    try:
        end_date = Date.fromisoformat(end) if end else today - timedelta(days=1)
        start_date = Date.fromisoformat(start) if start else end_date - timedelta(days=6)
    except ValueError as exc:
        raise HTTPException(422, f"dates must be YYYY-MM-DD: {exc}") from exc

    provider = OpenMeteo(engine.client, get_settings())
    try:
        days, hours, source = await provider.history(location, start_date, end_date)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, f"archive unavailable: {exc}") from exc

    system = _units(units)
    wanted = {t.strip().lower() for t in (include or "").split(",") if t.strip()}
    timezone = resolve_tz(location.timezone)
    body: dict = {
        "location": render_geo(location),
        "units": system.describe(),
        "range": {"start": start_date.isoformat(), "end": end_date.isoformat(),
                  "days": len(days)},
        "daily": [render_day(day, system) for day in days],
        "source": {
            "id": "open_meteo", "name": "Open-Meteo archive",
            "url": str(source.raw_url) if source.raw_url else OPEN_METEO_ARCHIVE,
            "attribution": provider.meta.attribution, "license": provider.meta.license,
            "model": "ERA5 / ERA5-Land blended with national reanalyses",
            "fixture": source.fixture,
        },
        "warnings": list(source.warnings),
    }
    if "hourly" in wanted:
        body["hourly"] = [render_hour(hour, system) for hour in hours]
    if "astro" in wanted:
        span = min(366, (end_date - start_date).days + 1)
        body["astro"] = [render_astro(row, system) for row in
                         astro_range(start_date, span, location.lat, location.lon, timezone)]
    return body


@app.get("/v1/selftest", tags=["meta"])
async def selftest(request: Request) -> dict:
    """Run every endpoint in-process and report what actually came back.

    One request instead of fifteen: call this after a deploy, from a monitor, or from
    the dashboard. It performs real upstream calls (through the cache) for the network
    sections, and asserts on the content, not just the status codes.
    """
    from .selftest import run as run_checks

    result = await run_checks(request.app)
    result["version"] = VERSION
    result["environment"] = {"offline": get_settings().offline,
                             "providers": sorted(p.meta.id for p in
                                                 engine_of(request).providers())}
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@app.get("/v1/debug/request", tags=["debug"])
async def debug_request(request: Request) -> dict:
    """What the runtime actually handed us. Is the rewrite eating the path?"""
    interesting = {"host", "accept", "user-agent", "x-forwarded-for", "x-forwarded-proto",
                   "x-vercel-original-path", "x-original-path", "x-forwarded-uri",
                   "x-invoke-path", "x-rewrite-url", "x-vercel-id", "x-matched-path"}
    headers = {k.lower(): v for k, v in request.headers.items() if k.lower() in interesting}
    return {
        "path": request.url.path,
        "query": request.url.query,
        "root_path": request.scope.get("root_path"),
        "raw_path": (request.scope.get("raw_path") or b"").decode("latin-1"),
        "headers": headers,
    }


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
