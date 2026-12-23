"""A self-test that runs the real endpoints against the real app.

``GET /v1/selftest`` exercises every route in-process through the ASGI app and reports
what came back, so "is my deployment healthy?" is one request instead of fifteen, and a
regression is a named failing check rather than a vague 502 somewhere downstream.

It is not a unit test suite -- that lives in ``tests/``. This is the thing you call after
a deploy, from a browser, a monitor, or ``curl``.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any, Callable

import httpx

Problem = str | None


@dataclass
class Check:
    name: str
    method: str
    path: str
    expect: int = 200
    body: dict[str, Any] | None = None
    verify: Callable[[dict], Problem] = lambda payload: None
    note: str = ""
    group: str = "api"
    tags: list[str] = field(default_factory=list)
    # fixture mode answers every geocode with the same place, so checks that assert
    # what the user *typed* resolved cannot mean anything there. They are skipped
    # rather than reported as failures.
    requires_live: bool = False
    # For routes that answer with HTML or JavaScript, assert the type instead of parsing JSON.
    content_type: str | None = None


# --- helpers ---------------------------------------------------------------
def _need(payload: dict, *path: str) -> Any:
    node: Any = payload
    for key in path:
        if isinstance(node, dict):
            if key not in node:
                raise AssertionError(f"missing {'.'.join(path)}")
            node = node[key]
        elif isinstance(node, list):
            node = node[int(key)]
        else:
            raise AssertionError(f"{'.'.join(path)} is not subscriptable at {key!r}")
    return node


def _num(value: Any, label: str) -> None:
    if not isinstance(value, (int, float)):
        raise AssertionError(f"{label} is {value!r}, expected a number")


def _iso(value: Any, label: str) -> None:
    if not isinstance(value, str) or "T" not in value:
        raise AssertionError(f"{label} is {value!r}, expected an ISO timestamp")


# --- the checks ------------------------------------------------------------
def _health(p: dict) -> Problem:
    if _need(p, "status") != "ok":
        raise AssertionError(f"status is {p.get('status')!r}")
    _need(p, "cache")
    _need(p, "circuits")
    if _need(p, "providers") < 10:
        raise AssertionError("provider catalogue is short")
    return None


def _providers(p: dict) -> Problem:
    enabled = _need(p, "enabled")
    if "open_meteo" not in enabled:
        raise AssertionError(f"open_meteo not enabled: {enabled}")
    if _need(p, "count") < 10:
        raise AssertionError("catalogue is missing providers")
    return None


def _current(p: dict) -> Problem:
    temperature = _need(p, "current", "temperature")
    _num(temperature, "current.temperature")
    if not -60 <= temperature <= 60:
        raise AssertionError(f"current.temperature out of range: {temperature}")
    _need(p, "current", "condition", "code")
    _need(p, "units", "temperature")
    _need(p, "location", "timezone")
    if len(_need(p, "location", "country_code")) != 2:
        raise AssertionError("location.country_code is not an ISO 3166 code")
    return None


def _qualifier(p: dict) -> Problem:
    """'City, Country' has to disambiguate: there are two Hyderabads, 1600 km apart."""
    results = _need(p, "results")
    if not results:
        raise AssertionError("no geocoding results")
    top = results[0]
    if top.get("country_code") != "PK":
        raise AssertionError(f"top hit for 'Hyderabad, Pakistan' is "
                             f"{top.get('country_code')}, not PK")
    latitude = top.get("latitude")
    _num(latitude, "latitude")
    if abs(latitude - 25.39689) > 0.5:
        raise AssertionError(f"top hit is not the Pakistani Hyderabad (lat {latitude})")
    return None


def _hourly(p: dict) -> Problem:
    hours = _need(p, "hourly")
    if len(hours) != 6:
        raise AssertionError(f"asked for 6 hours, got {len(hours)}")
    for hour in hours[:3]:
        _iso(_need(hour, "time"), "hourly[].time")
        _num(_need(hour, "temperature"), "hourly[].temperature")
    return None


def _daily(p: dict) -> Problem:
    days = _need(p, "daily")
    if len(days) < 5:
        raise AssertionError(f"asked for 5 days, got {len(days)}")
    first = days[0]
    _num(_need(first, "temperature", "max"), "daily[].temperature.max")
    _iso(_need(first, "sun", "sunrise"), "daily[].sun.sunrise")
    _need(first, "condition", "code")
    _need(first, "moon", "phase")
    return None


PHASES = {"new", "waxing_crescent", "first_quarter", "waxing_gibbous",
          "full", "waning_gibbous", "last_quarter", "waning_crescent"}


def _astro(p: dict) -> Problem:
    rows = _need(p, "astro")
    if not rows:
        raise AssertionError("no astro rows")
    row = rows[0]
    _iso(_need(row, "sun", "sunrise"), "astro[].sun.sunrise")
    _iso(_need(row, "sun", "sunset"), "astro[].sun.sunset")
    _iso(_need(row, "twilight", "civil", "begin"), "astro[].twilight.civil.begin")
    _iso(_need(row, "twilight", "nautical", "begin"), "astro[].twilight.nautical.begin")
    if _need(row, "moon", "phase") not in PHASES:
        raise AssertionError(f"unexpected moon phase {p!r}")
    illumination = _need(row, "moon", "illumination")
    if not 0 <= illumination <= 1:
        raise AssertionError(f"illumination out of range: {illumination}")
    if _need(row, "computed_locally") is not True:
        raise AssertionError("astronomy was not solved locally")
    return None


def _astro_polar(p: dict) -> Problem:
    """Tromso in late December: the sun does not rise, and that must be stated."""
    row = _need(p, "astro")[0]
    if _need(row, "sun", "polar_night") is not True:
        raise AssertionError("expected polar night at 69.6 N in December")
    if _need(row, "sun", "sunrise") is not None:
        raise AssertionError("polar night should have no sunrise")
    return None


def _air(p: dict) -> Problem:
    aqi = _need(p, "air_quality", "aqi")
    if aqi.get("us") is None and aqi.get("eu") is None:
        raise AssertionError("no AQI value")
    return None


def _alerts(p: dict) -> Problem:
    """Empty is a legitimate answer for alerts. An unexplained empty is a bug."""
    alerts = _need(p, "alerts")
    if not isinstance(alerts, list):
        raise AssertionError("alerts is not a list")
    if alerts:
        for key in ("id", "title", "severity"):
            _need(alerts[0], key)
    else:
        explained = (p.get("warnings") or (p.get("consensus") or {}).get("notes") or [])
        if not explained:
            raise AssertionError("no alerts, and no warning saying why")
    _need(p, "location", "latitude")
    _need(p, "meta", "sections")
    return None


def _forecast_sections(p: dict) -> Problem:
    for section in ("current", "hourly", "daily", "astro"):
        _need(p, section)
    if _need(p, "meta", "sections") and "air" in _need(p, "meta", "sections"):
        raise AssertionError("sections filter leaked an unrequested section")
    return None


def _aggregate(p: dict) -> Problem:
    used = _need(p, "consensus", "providers_used")
    if not used:
        raise AssertionError("no provider contributed to the merge")
    if not any(source.get("ok") for source in _need(p, "sources")):
        raise AssertionError("every source is marked failed")
    _num(_need(p, "current", "temperature"), "current.temperature")
    if not _need(p, "daily"):
        raise AssertionError("no daily forecast was merged")
    fields = _need(p, "consensus", "fields")
    if len(used) > 1:
        # agreement is only meaningful between sources; one provider cannot disagree
        if not fields:
            raise AssertionError("two providers merged but nothing was compared")
        for key in ("field", "n", "agreement"):
            _need(fields[0], key)
    return None


def _history(p: dict) -> Problem:
    days = _need(p, "daily")
    if len(days) != 2:
        raise AssertionError(f"expected 2 archive days, got {len(days)}")
    _num(_need(days[0], "temperature", "max"), "history.temperature.max")
    if _need(p, "source", "id") != "open_meteo":
        raise AssertionError("history source is not open_meteo")
    return None


def _plan(p: dict) -> Problem:
    forecast = _need(p, "urls", "forecast")
    if "api.open-meteo.com" not in forecast:
        raise AssertionError(f"plan URL looks wrong: {forecast}")
    _need(p, "point", "lat")
    return None


def _mirror(p: dict) -> Problem:
    _num(_need(p, "current", "temperature"), "mirror current.temperature")
    if _need(p, "meta", "transport") != "mirror":
        raise AssertionError("mirror did not use the mirror transport")
    return None


def _raw(p: dict) -> Problem:
    _need(p, "payload", "current")
    if _need(p, "provider") != "open_meteo":
        raise AssertionError("raw returned the wrong provider")
    return None


def _geocode(p: dict) -> Problem:
    results = _need(p, "results")
    if not results:
        raise AssertionError("no geocoding results")
    _need(results[0], "label")
    return None


def _index(p: dict) -> Problem:
    if p.get("format") != "json":
        raise AssertionError("the index does not declare its format")
    if not p.get("endpoints"):
        raise AssertionError("the index lists no endpoints")
    if "/v1/current" not in {e["path"] for e in p["endpoints"]}:
        raise AssertionError("the index is missing /v1/current")
    return None


def _openapi(p: dict) -> Problem:
    paths = _need(p, "paths")
    for route in ("/v1/forecast", "/v1/current", "/v1/history", "/v1/mirror",
                  "/v1/plan/{provider_id}", "/v1/selftest"):
        if route not in paths:
            raise AssertionError(f"OpenAPI is missing {route}")
    return None


TINY_MIRROR_BODY = {
    "location": {"name": "Mirror", "lat": 51.5, "lon": -0.12, "timezone": "Europe/London"},
    "responses": {
        "forecast": {
            "latitude": 51.5, "longitude": -0.12, "timezone": "Europe/London",
            "utc_offset_seconds": 0, "elevation": 16.0,
            "current": {"time": "2026-01-01T12:00", "temperature_2m": 7.5,
                        "relative_humidity_2m": 80, "apparent_temperature": 5.0,
                        "is_day": 1, "precipitation": 0.0, "weather_code": 3,
                        "cloud_cover": 90, "pressure_msl": 1011.0,
                        "wind_speed_10m": 12.0, "wind_direction_10m": 250,
                        "wind_gusts_10m": 20.0},
            "daily": {"time": ["2026-01-01"], "weather_code": [3],
                      "temperature_2m_max": [9.0], "temperature_2m_min": [4.0],
                      "sunrise": ["2026-01-01T08:05"], "sunset": ["2026-01-01T16:00"],
                      "daylight_duration": [28500.0], "uv_index_max": [0.6],
                      "precipitation_sum": [0.0], "precipitation_hours": [0.0],
                      "precipitation_probability_max": [10], "wind_speed_10m_max": [20.0],
                      "wind_gusts_10m_max": [30.0], "wind_direction_10m_dominant": [250]},
        }
    },
    "units": "metric", "days": 1, "hours": 1, "sections": "current,daily,astro",
}


CHECKS: list[Check] = [
    Check("health", "GET", "/v1/health", verify=_health, group="meta",
          note="liveness, cache and breaker state"),
    Check("providers", "GET", "/v1/providers", verify=_providers, group="meta",
          note="capability matrix and the enabled set"),
    Check("openapi", "GET", "/openapi.json", verify=_openapi, group="meta",
          note="the published contract"),
    Check("current", "GET", "/v1/current?q=Hyderabad,%20Pakistan&units=metric",
          verify=_current, note="merged current conditions, qualifier-aware geocoding"),
    Check("hourly", "GET", "/v1/hourly?q=Hyderabad,%20Pakistan&hours=6", verify=_hourly),
    Check("daily", "GET", "/v1/daily?q=Hyderabad,%20Pakistan&days=5", verify=_daily,
          note="daily forecast with sun and moon attached"),
    Check("astro", "GET", "/v1/astro?q=Hyderabad,%20Pakistan&days=2",
          verify=_astro, group="astronomy",
          note="sun, twilight and moon solved locally, no provider involved"),
    Check("astro-polar", "GET", "/v1/astro?lat=69.6492&lon=18.9553&tz=Europe/Oslo&days=1",
          verify=_astro_polar, group="astronomy",
          note="polar night is reported, not faked with a 00:00 sunrise"),
    Check("air", "GET", "/v1/air?q=Hyderabad,%20Pakistan", verify=_air, group="air"),
    Check("alerts", "GET", "/v1/alerts?q=London", verify=_alerts,
          note="provider-gated: an empty answer must say why"),
    Check("forecast", "GET", "/v1/forecast?q=Hyderabad,%20Pakistan&days=3&hours=6"
                              "&sections=current,hourly,daily,astro",
          verify=_forecast_sections, note="sections filter honoured"),
    Check("aggregate", "GET", "/v1/aggregate?q=Hyderabad,%20Pakistan&days=2&hours=3",
          verify=_aggregate, note="consensus arithmetic"),
    Check("history", "GET", "/v1/history?q=London&start=2026-12-01&end=2026-12-02"
                             "&include=hourly", verify=_history, group="history",
          note="ERA5 archive"),
    Check("plan", "GET", "/v1/plan/open_meteo?lat=25.3969&lon=68.3772&days=3",
          verify=_plan, group="mirror", note="the URLs the adapter would call"),
    Check("mirror", "POST", "/v1/mirror", body=TINY_MIRROR_BODY, verify=_mirror,
          group="mirror", note="caller-supplied bodies, server-side parsing"),
    Check("raw", "GET", "/v1/raw/open_meteo?q=Hyderabad,%20Pakistan&days=1&hours=1",
          verify=_raw, group="debug"),
    Check("geocode-qualifier", "GET", "/v1/geocode?q=Hyderabad,%20Pakistan&count=3",
          verify=_qualifier, requires_live=True,
          note="'City, Country' picks the right one of the two Hyderabads"),
    Check("geocode", "GET",  "/v1/geocode?q=Karachi&limit=3", verify=_geocode),
    Check("units-imperial", "GET", "/v1/current?q=London&units=imperial",
          verify=lambda p: None if p["units"]["temperature"] == "°F"
          else (_ for _ in ()).throw(AssertionError("imperial did not switch units")),
          group="units"),
    Check("index", "GET", "/", group="meta", verify=_index,
          note="machine-readable index, JSON only"),
    Check("no-html", "GET", "/docs", expect=404, group="meta",
          note="no rendered surface exists"),
    Check("error-422", "GET", "/v1/forecast", expect=422, group="errors",
          note="no location supplied"),
    Check("error-404", "GET", "/v1/raw/nope", expect=404, group="errors"),
    Check("error-400", "GET", "/v1/forecast?q=London&units=furlongs", expect=400,
          group="errors"),
]


async def run(app=None, *, timeout: float = 25.0, base_url: str | None = None) -> dict:
    """Run every check concurrently and summarise the result.

    Either pass an ASGI `app` to test in-process (what ``/v1/selftest`` does, and what
    a cold-start health check should do), or a `base_url` to test a deployment over the
    network (what ``python -m weatherapi verify <url>`` does).
    """
    if app is None and base_url is None:
        raise ValueError("pass an ASGI app or a base_url")
    started = time.perf_counter()
    semaphore = asyncio.Semaphore(6)

    client_args: dict[str, Any] = {"timeout": timeout}
    if base_url is None:
        client_args.update(transport=httpx.ASGITransport(app=app), base_url="http://selftest")
    else:
        client_args.update(base_url=base_url.rstrip("/"), follow_redirects=False)

    async with httpx.AsyncClient(**client_args) as client:
        offline = False
        try:
            probe = await client.get("/v1/health")
            offline = bool(probe.json().get("offline"))
        except Exception:  # a server too broken to answer /v1/health still gets checked
            pass

        async def one(check: Check) -> dict:
            async with semaphore:
                began = time.perf_counter()
                if check.requires_live and offline:
                    return {"check": check.name, "group": check.group, "ok": True,
                            "status": None, "skipped": True, "note": check.note,
                            "problem": None, "duration_ms": 0.0}
                try:
                    response = await client.request(check.method, check.path,
                                                    json=check.body)
                    problem = None
                    if response.status_code != check.expect:
                        problem = f"expected {check.expect}, got {response.status_code}"
                    elif check.content_type is not None:
                        served = response.headers.get("content-type", "")
                        if not served.startswith(check.content_type):
                            problem = f"content-type is {served!r}"
                    elif check.verify is not None:
                        payload = response.json()
                        problem = check.verify(payload)
                    return {
                        "check": check.name,
                        "group": check.group,
                        "ok": problem is None,
                        "status": response.status_code,
                        "ms": round((time.perf_counter() - began) * 1000),
                        "note": check.note,
                        **({"problem": problem} if problem else {}),
                    }
                except Exception as exc:  # noqa: BLE001 - a check may fail any way it likes
                    return {
                        "check": check.name,
                        "group": check.group,
                        "ok": False,
                        "status": None,
                        "ms": round((time.perf_counter() - began) * 1000),
                        "note": check.note,
                        "problem": f"{type(exc).__name__}: {exc}",
                    }

        results = await asyncio.gather(*(one(check) for check in CHECKS))

    skipped = [r for r in results if r.get("skipped")]
    passed = [r for r in results if r["ok"] and not r.get("skipped")]
    failed = [r for r in results if not r["ok"]]
    by_group: dict[str, list[dict]] = {}
    for row in results:
        by_group.setdefault(row["group"], []).append(row)

    return {
        "ok": not failed,
        "passed": len(passed),
        "failed": len(failed),
        "skipped": len(skipped),
        "total": len(results),
        "duration_ms": round((time.perf_counter() - started) * 1000),
        "groups": {name: {"passed": sum(1 for r in rows if r["ok"]),
                          "failed": sum(1 for r in rows if not r["ok"])}
                   for name, rows in sorted(by_group.items())},
        "checks": results,
    }


__all__ = ["run", "CHECKS"]
