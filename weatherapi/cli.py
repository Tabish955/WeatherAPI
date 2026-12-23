"""Command line: serve the API, inspect the catalogue, probe the outside world.

The important command here is ``probe``. Everything in this repository that talks to
an undocumented endpoint was written against fixtures, because the sandbox it was
built in had no route to accuweather.com. ``probe`` is how you close that loop on a
machine that does have a route: it calls each provider live, reports status/latency/
shape, and (with ``--record``) writes the real payloads into ``fixtures/live/`` so the
adapters can be re-tested against reality.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import date as Date

from .core.aggregate import WANT_ALL, Engine
from .core.astro import compute_astro, resolve_tz
from .core.config import get_settings
from .core.http import HttpClient
from .core.render import render_bundle
from .core.units import UnitSystem
from .providers.base import Section
from .providers.registry import BY_ID, meta_catalogue


def _print(obj) -> None:
    print(json.dumps(obj, indent=2, default=str, ensure_ascii=False))


async def cmd_providers(args) -> int:
    settings = get_settings()
    client = HttpClient(settings)
    engine = Engine(client, settings)
    rows = []
    for row in meta_catalogue():
        provider = BY_ID[row["id"]](client, settings)
        ok, reason = provider.available()
        rows.append({
            "id": row["id"], "name": row["name"], "enabled": row["id"] in {
                p.meta.id for p in engine.providers()},
            "available": ok, "reason": reason, "auth": row["auth"],
            "sections": ",".join(row["capabilities"]), "weight": row["weight"],
            "status": row["status"], "evidence": row["evidence"],
            "priority": row["priority"], "regions": ",".join(row["regions"]),
        })
    width = max(len(r["id"]) for r in rows) + 2
    print(f"{'provider':<{width}}{'avail':<7}{'weight':<8}{'status':<14}{'evidence':<11}sections")
    print("-" * 96)
    for row in rows:
        print(f"{row['id']:<{width}}{'yes' if row['available'] else 'no':<7}"
              f"{row['weight']:<8}{row['status']:<14}{row['evidence']:<11}{row['sections']}")
        if row["reason"]:
            print(f"{'':<{width}}  note: {row['reason']}")
    await engine.aclose()
    return 0


async def cmd_probe(args) -> int:
    settings = get_settings()
    client = HttpClient(settings)
    engine = Engine(client, settings)
    location = await engine.resolve_location(query=args.query, lat=args.lat, lon=args.lon,
                                             name=args.name)
    print(f"probing as: {location.label} ({location.lat}, {location.lon}) "
          f"tz={location.timezone}\n")
    targets = args.providers or [p.meta.id for p in engine.providers()]
    report = []
    for pid in targets:
        provider = BY_ID[pid](client, settings)
        ok, reason = provider.available()
        if not ok:
            print(f"{pid:<12} unavailable: {reason}")
            report.append({"provider": pid, "ok": False, "reason": reason})
            continue
        try:
            payload = await provider.fetch(location, set(WANT_ALL),
                                           hours=args.hours, days=args.days)
            summary = {
                "provider": pid, "ok": True, "latency_ms": round(payload.latency_ms or 0, 1),
                "sections": sorted(payload.sections),
                "current": payload.current.temp_c if payload.current else None,
                "hourly": len(payload.hourly), "daily": len(payload.daily),
                "alerts": len(payload.alerts), "warnings": payload.warnings[:3],
            }
            print(f"{pid:<12} ok  {summary['latency_ms']:>7.1f} ms  "
                  f"sections={','.join(summary['sections']) or '-'}  "
                  f"temp={summary['current']}  h={summary['hourly']} d={summary['daily']}")
            for warning in payload.warnings[:3]:
                print(f"{'':<12}  ! {warning}")
            if args.record:
                _record(pid, payload)
            report.append(summary)
        except Exception as exc:  # noqa: BLE001
            print(f"{pid:<12} FAILED: {type(exc).__name__}: {exc}")
            report.append({"provider": pid, "ok": False, "reason": str(exc)})
    if args.json:
        _print(report)
    await engine.aclose()
    return 0 if any(r.get("ok") for r in report) else 1


def _record(provider_id: str, payload) -> None:
    out = get_settings().fixture_dir() / "live" / provider_id
    out.mkdir(parents=True, exist_ok=True)
    from dataclasses import asdict

    from .core.aggregate import _jsonable
    (out / "payload.json").write_text(
        json.dumps(_jsonable(asdict(payload)), indent=2, default=str), encoding="utf-8")
    print(f"{'':<12}  -> recorded normalized payload to {out / 'payload.json'}")


async def cmd_get(args) -> int:
    settings = get_settings()
    engine = Engine(HttpClient(settings), settings)
    location = await engine.resolve_location(query=args.query, lat=args.lat, lon=args.lon,
                                             name=args.name)
    wanted = {Section.CURRENT, Section.HOURLY, Section.DAILY, Section.ASTRO,
              Section.ALERTS, Section.AIR}
    bundle = await engine.bundle(location, want=wanted, hours=args.hours, days=args.days)
    _print(render_bundle(bundle, UnitSystem.parse(args.units), wanted))
    await engine.aclose()
    return 0


def cmd_astro(args) -> int:
    tz = resolve_tz(args.tz)
    day = Date.fromisoformat(args.date) if args.date else None
    if day is None:
        from datetime import datetime
        day = datetime.now(tz).date()
    result = compute_astro(day, args.lat, args.lon, tz)
    _print({
        "date": result.date.isoformat(), "timezone": result.timezone,
        "sunrise": result.sunrise, "sunset": result.sunset,
        "solar_noon": result.solar_noon, "day_length_seconds": result.day_length_seconds,
        "civil_twilight_begin": result.civil_twilight_begin,
        "civil_twilight_end": result.civil_twilight_end,
        "nautical_twilight_begin": result.nautical_twilight_begin,
        "astronomical_twilight_begin": result.astronomical_twilight_begin,
        "golden_hour_morning_end": result.golden_hour_morning_end,
        "golden_hour_evening_start": result.golden_hour_evening_start,
        "moonrise": result.moonrise, "moonset": result.moonset,
        "moon_phase": result.moon_phase_name, "moon_illumination": result.moon_illumination,
        "max_solar_altitude": result.max_solar_altitude,
        "polar_day": result.polar_day, "polar_night": result.polar_night,
    })
    return 0


def cmd_serve(args) -> int:
    import os

    import uvicorn
    from .core.config import reset_settings

    if getattr(args, "demo", False):
        os.environ["WEATHERAPI_OFFLINE"] = "1"
        os.environ.setdefault("WEATHERAPI_FIXTURE_FALLBACK", "1")
        reset_settings()
        from . import fixtures_builder
        fixtures_builder.ensure_fresh()
        print("demo mode: serving from fixtures, no outbound requests")
    uvicorn.run("weatherapi.api.app:app", host=args.host, port=args.port,
                reload=args.reload, log_level=args.log_level)
    return 0


def cmd_selftest(args) -> int:
    """No network: prove the parts that must never break."""
    from .core.astro import compute_astro
    from .core.codes import Condition, from_bbc, from_text, from_weather_com, from_wmo
    from .core.units import UnitSystem, beaufort, kmh_to, wind_direction_compass

    checks: list[tuple[str, bool]] = []
    checks.append(("WMO 0 -> clear", from_wmo(0) is Condition.CLEAR))
    checks.append(("WMO 95 -> thunderstorm", from_wmo(95) is Condition.THUNDERSTORM))
    checks.append(("weather.com 16 -> snow", from_weather_com(16) is Condition.SNOW))
    checks.append(("bbc 11 -> drizzle", from_bbc(11) is Condition.DRIZZLE))
    checks.append(("text 'Light rain shower' -> rain-ish",
                   from_text("Light rain shower").is_precipitation))
    checks.append(("imperial wind", kmh_to(UnitSystem.IMPERIAL, 36) == 36 / 1.609344))
    checks.append(("compass 350 -> N", wind_direction_compass(350) == "N"))
    checks.append(("beaufort 30 km/h -> 5", beaufort(30) == 5))
    checks.append(("beaufort 40 km/h -> 6", beaufort(40) == 6))
    london = compute_astro(Date(2024, 6, 21), 51.5074, -0.1278, resolve_tz("Europe/London"))
    checks.append(("London solstice sunrise before 05:00",
                   london.sunrise is not None and london.sunrise.hour < 5))
    checks.append(("London solstice day length > 16h",
                   (london.day_length_seconds or 0) > 16 * 3600))
    tromso = compute_astro(Date(2024, 6, 21), 69.6492, 18.9553, resolve_tz("Europe/Oslo"))
    checks.append(("Tromso midnight sun", tromso.polar_day and tromso.sunrise is None))

    failed = 0
    for name, ok in checks:
        print(f"  [{'PASS' if ok else 'FAIL'}] {name}")
        failed += 0 if ok else 1
    print(f"\n{len(checks) - failed}/{len(checks)} checks passed")
    return 1 if failed else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="weatherapi",
                                     description="Multi-source weather API")
    sub = parser.add_subparsers(dest="command", required=True)

    serve = sub.add_parser("serve", help="run the HTTP API")
    serve.add_argument("--host", default="0.0.0.0")
    serve.add_argument("--port", type=int, default=8080)
    serve.add_argument("--reload", action="store_true")
    serve.add_argument("--log-level", default="info")
    serve.add_argument("--demo", action="store_true",
                       help="serve from fixtures (no network required)")
    serve.set_defaults(func=cmd_serve, is_async=False)

    prov = sub.add_parser("providers", help="list providers and their capabilities")
    prov.set_defaults(func=cmd_providers, is_async=True)

    probe = sub.add_parser("probe", help="call providers live and report what came back")
    probe.add_argument("providers", nargs="*", help="provider ids (default: all enabled)")
    probe.add_argument("--query", "-q", default="London")
    probe.add_argument("--lat", type=float)
    probe.add_argument("--lon", type=float)
    probe.add_argument("--name")
    probe.add_argument("--hours", type=int, default=24)
    probe.add_argument("--days", type=int, default=3)
    probe.add_argument("--record", action="store_true", help="save normalized payloads")
    probe.add_argument("--json", action="store_true")
    probe.set_defaults(func=cmd_probe, is_async=True)

    get = sub.add_parser("get", help="print a merged forecast as JSON")
    get.add_argument("--query", "-q")
    get.add_argument("--lat", type=float)
    get.add_argument("--lon", type=float)
    get.add_argument("--name")
    get.add_argument("--units", default="metric")
    get.add_argument("--hours", type=int, default=24)
    get.add_argument("--days", type=int, default=8)
    get.set_defaults(func=cmd_get, is_async=True)

    astro = sub.add_parser("astro", help="solve sun/moon times locally (no network)")
    astro.add_argument("--lat", type=float, required=True)
    astro.add_argument("--lon", type=float, required=True)
    astro.add_argument("--tz", default="UTC")
    astro.add_argument("--date")
    astro.set_defaults(func=cmd_astro, is_async=False)

    selftest = sub.add_parser("selftest", help="run offline invariants (no network)")
    selftest.set_defaults(func=cmd_selftest, is_async=False)

    verify = sub.add_parser("verify", help="check every endpoint of a running deployment")
    verify.add_argument("base_url", help="e.g. https://weatherapi-gray.vercel.app")
    verify.add_argument("--timeout", type=float, default=25.0)
    verify.add_argument("--json", action="store_true", help="print the raw report")
    verify.set_defaults(func=cmd_verify, is_async=True)
    return parser


async def cmd_verify(args) -> int:
    """Point the same battery at a live URL, so 'it works on my machine' is checkable."""
    from .api.selftest import run

    report = await run(base_url=args.base_url, timeout=args.timeout)
    if args.json:
        print(json.dumps(report, indent=2, default=str))
    else:
        print(f"{args.base_url}  version {report.get('version', '?')}")
        for row in report["checks"]:
            mark = "skip" if row.get("skipped") else ("pass" if row["ok"] else "FAIL")
            print(f"  {mark:4} {row['check']:<16} {str(row.get('status') or ''):>4}  "
                  f"{(row.get('problem') or row.get('note') or '')[:84]}")
        skipped = report.get("skipped") or 0
        line = f"\n{report['passed']}/{report['total'] - skipped} passed"
        if skipped:
            line += f", {skipped} skipped (fixture mode)"
        line += f" in {report['duration_ms']:.0f} ms"
        if not report["ok"]:
            line += "  -- FAILURES ABOVE"
        print(line)
    return 0 if report["ok"] else 1


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if getattr(args, "is_async", False):
        return asyncio.run(args.func(args))
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
