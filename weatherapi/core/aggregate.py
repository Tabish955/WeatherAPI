"""The aggregator: fan out, then merge with published reasoning.

Design rules, in priority order:

1. **Never depend on one source.** Every section is attempted at every capable
   provider concurrently; failures are collected, not raised.
2. **Prefer the source, not the average.** For most fields we take a weighted mean
   with outlier rejection, but for wind direction we take a *circular* mean, and for
   conditions we take a weighted vote with a severity tie-break.
3. **Show your work.** The bundle carries ``sources`` (who answered, how fast, whether
   it was cached) and ``consensus`` (per-field spread, agreement score, and every
   disagreement found). An API that says "21 C" and hides that three providers said
   18, 21 and 24 is lying by omission.
4. **Compute what you can.** Astronomy is solved locally, so it is always present and
   always consistent, even with every upstream down.
"""

from __future__ import annotations

import asyncio
import math
from dataclasses import dataclass, field
from datetime import date as Date
from datetime import datetime, timezone
from statistics import median
from typing import Any, Iterable, Sequence

from .astro import compute_astro_range, resolve_tz
from .codes import Condition
from .config import Settings, get_settings
from .http import HttpClient, Unsupported
from .models import (Alert, Astro, Consensus, ConditionInfo, Day, FieldAgreement,
                     GeoPoint, Hour, Model, ProviderRef, WeatherBundle)
from ..providers.base import Provider, ProviderPayload, Section
from ..providers.registry import BY_ID, PRIORITY, build_providers

WANT_ALL = {Section.CURRENT, Section.HOURLY, Section.DAILY, Section.ASTRO,
            Section.ALERTS, Section.AIR}

#: Field tolerances used to score agreement between providers. A spread at or above
#: the tolerance scores 0; identical values score 1.
TOLERANCES: dict[str, float] = {
    "temp_c": 3.0, "feels_like_c": 4.0, "dew_point_c": 3.0,
    "humidity_pct": 12.0, "pressure_hpa": 4.0,
    "wind_kph": 8.0, "wind_gust_kph": 12.0, "cloud_cover_pct": 25.0,
    "visibility_km": 5.0, "uv_index": 2.0,
    "precip_mm": 2.0, "precip_prob_pct": 25.0, "precip_rate_mm_h": 1.5,
    "snow_mm": 2.0,
    "temp_max_c": 3.0, "temp_min_c": 3.0, "temp_avg_c": 3.0,
    "wind_max_kph": 10.0, "uv_index_max": 2.0, "humidity_avg_pct": 15.0,
    "aqi_us": 25.0, "pm2_5_ugm3": 8.0, "pm10_ugm3": 12.0,
}
DEFAULT_TOLERANCE = 5.0

NUMERIC = (int, float)


@dataclass
class MergeResult:
    model: Model
    agreements: list[FieldAgreement] = field(default_factory=list)
    disagreements: list[str] = field(default_factory=list)


def _weighted_mean(values: Sequence[tuple[float, float]], tolerance: float) -> tuple[float | None, float]:
    """Weighted mean with median-absolute-deviation outlier rejection.

    Returns (value, spread). Rejection matters: one provider with a stuck sensor or a
    wrong timezone can otherwise drag the answer by several degrees.
    """
    if not values:
        return None, 0.0
    numbers = [v for v, _ in values]
    spread = max(numbers) - min(numbers)
    if len(numbers) == 1:
        return numbers[0], 0.0
    centre = median(numbers)
    deviations = [abs(v - centre) for v in numbers]
    mad = median(deviations)
    limit = max(3.0 * mad, tolerance * 0.5)
    kept = [(v, w) for v, w in values if abs(v - centre) <= limit] or values
    total_weight = sum(w for _, w in kept)
    if total_weight <= 0:
        return centre, spread
    return sum(v * w for v, w in kept) / total_weight, spread


def _circular_mean(values: Sequence[tuple[float, float]]) -> float | None:
    """Direction needs vector averaging; 350 deg and 10 deg average to 0, not 180."""
    if not values:
        return None
    x = sum(w * math.cos(math.radians(v)) for v, w in values)
    y = sum(w * math.sin(math.radians(v)) for v, w in values)
    if abs(x) < 1e-9 and abs(y) < 1e-9:
        return values[0][0]
    angle = (math.degrees(math.atan2(y, x)) + 360.0) % 360.0
    return 0.0 if angle > 359.99 else angle


def _agreement(field_name: str, values: list[float]) -> tuple[float, float]:
    if len(values) < 2:
        return 0.0, 1.0
    spread = max(values) - min(values)
    tolerance = TOLERANCES.get(field_name, DEFAULT_TOLERANCE)
    score = max(0.0, min(1.0, 1.0 - spread / tolerance)) if tolerance else 1.0
    return spread, round(score, 3)


def _is_number(value: Any) -> bool:
    return isinstance(value, NUMERIC) and not isinstance(value, bool)


def _jsonable(value):
    """Dataclass payloads contain datetimes, sets and enums; make them JSON-safe."""
    if isinstance(value, dict):
        return {k: _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_jsonable(v) for v in value]
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Date):
        return value.isoformat()
    if hasattr(value, "value") and hasattr(value, "name"):     # Enum
        return value.value
    return value


def _split_qualifier(query: str) -> tuple[str, str | None]:
    """`"Hyderabad, Pakistan"` -> `("Hyderabad", "pakistan")`."""
    parts = [part.strip() for part in query.split(",") if part.strip()]
    if len(parts) < 2:
        return query.strip(), None
    return parts[0], " ".join(parts[1:]).lower()


def _best_match(results: list[GeoPoint], qualifier: str | None) -> GeoPoint | None:
    """First result whose country, region or country code matches the qualifier."""
    if not qualifier:
        return None
    needle = qualifier.strip().lower()
    for point in results:
        haystack = " ".join(str(part) for part in (
            point.country, point.country_code, point.admin1, point.admin2) if part).lower()
        if needle in haystack or (point.country_code or "").lower() == needle:
            return point
    return None


def astro_range(start: Date, days: int, lat: float, lon: float,
                tz) -> list[Astro]:
    """Solved astronomy for `days` days from `start`, as canonical Astro records."""
    out: list[Astro] = []
    for day in compute_astro_range(start, days, lat, lon, tz):
        out.append(Astro(
            date=day.date, timezone=day.timezone,
            sunrise=day.sunrise, sunset=day.sunset, solar_noon=day.solar_noon,
            day_length_seconds=day.day_length_seconds,
            civil_twilight_begin=day.civil_twilight_begin,
            civil_twilight_end=day.civil_twilight_end,
            nautical_twilight_begin=day.nautical_twilight_begin,
            nautical_twilight_end=day.nautical_twilight_end,
            astronomical_twilight_begin=day.astronomical_twilight_begin,
            astronomical_twilight_end=day.astronomical_twilight_end,
            golden_hour_morning_end=day.golden_hour_morning_end,
            golden_hour_evening_start=day.golden_hour_evening_start,
            blue_hour_morning=day.blue_hour_morning,
            blue_hour_evening=day.blue_hour_evening,
            max_solar_altitude=day.max_solar_altitude,
            moonrise=day.moonrise, moonset=day.moonset,
            moon_illumination=day.moon_illumination,
            moon_phase_angle=day.moon_phase_angle,
            moon_phase_name=day.moon_phase_name,
            polar_day=day.polar_day, polar_night=day.polar_night,
            computed=True,
        ))
    return out


def _summarise_agreements(rows: list[FieldAgreement], prefix: str) -> list[FieldAgreement]:
    """Collapse per-bucket agreement into one row per field.

    A 48-hour merge produces 48 comparisons of `temp_c`; publishing all of them buries
    the signal. Consumers want "temperature agreed to within 0.4 degrees on average,
    worst spread 2.1" -- one line per field, with the bucket count attached.
    """
    grouped: dict[str, list[FieldAgreement]] = {}
    for row in rows:
        grouped.setdefault(row.field, []).append(row)
    out: list[FieldAgreement] = []
    for name, items in grouped.items():
        spreads = [i.spread for i in items if i.spread is not None]
        scores = [i.agreement for i in items if i.agreement is not None]
        out.append(FieldAgreement(
            field=f"{prefix}.{name}",
            value=None,
            spread=round(sum(spreads) / len(spreads), 3) if spreads else None,
            agreement=round(sum(scores) / len(scores), 3) if scores else None,
            n=sum(i.n for i in items),
            values={},
        ))
    return sorted(out, key=lambda f: -f.n)


class Engine:
    """Owns the transport, the provider set, and the merge policy."""

    def __init__(self, client: HttpClient | None = None, settings: Settings | None = None):
        self.settings = settings or get_settings()
        self.client = client or HttpClient(self.settings)
        self._providers: list[Provider] | None = None
        self._provider_notes: dict[str, str] = {}

    async def aclose(self) -> None:
        await self.client.aclose()

    # --- provider selection ------------------------------------------------
    def providers(self, only: Iterable[str] | None = None) -> list[Provider]:
        if only is not None:
            return build_providers(self.client, self.settings, only=list(only))
        if self._providers is None:
            self._providers = build_providers(self.client, self.settings)
            for cls in BY_ID.values():
                ok, reason = cls(self.client, self.settings).available()
                if not ok and reason:
                    self._provider_notes[cls.meta.id] = reason
        return self._providers

    def select(self, want: set[str], country_code: str | None,
               only: Iterable[str] | None = None) -> tuple[list[Provider], list[str]]:
        """Providers that can serve this request, plus the ones we skipped and why."""
        chosen: list[Provider] = []
        skipped: list[str] = []
        for provider in self.providers(only):
            meta = provider.meta
            if not (set(meta.capabilities) & want):
                skipped.append(f"{meta.id}: no capable section")
                continue
            if not provider.covers(country_code):
                skipped.append(f"{meta.id}: not available for {country_code or 'this region'}")
                continue
            ok, reason = provider.available()
            if not ok:
                skipped.append(reason or f"{meta.id}: unavailable")
                continue
            chosen.append(provider)
        chosen.sort(key=lambda p: (-p.meta.weight, PRIORITY.index(p.meta.id)
                                   if p.meta.id in PRIORITY else 99))
        return chosen, skipped

    # --- location ----------------------------------------------------------
    async def resolve_location(self, *, query: str | None = None, lat: float | None = None,
                               lon: float | None = None, name: str | None = None,
                               timezone_name: str | None = None,
                               country_code: str | None = None) -> GeoPoint:
        if lat is not None and lon is not None:
            point = GeoPoint(name=name or f"{lat:.3f},{lon:.3f}", lat=float(lat), lon=float(lon),
                             timezone=timezone_name, country_code=country_code)
            if not timezone_name:
                point.timezone = await self._infer_timezone(point)
            if not name:
                reverse = await self._reverse_geocode(point)
                if reverse:
                    point.name = reverse.name
                    point.admin1 = reverse.admin1
                    point.country = reverse.country
                    point.country_code = reverse.country_code or point.country_code
                    point.timezone = point.timezone or reverse.timezone
            return point
        if not query:
            raise ValueError("provide either `q` or `lat`+`lon`")

        # "Hyderabad, Pakistan" is a perfectly ordinary thing for a person to type and
        # a reliably bad thing to send to a gazetteer, which will happily return the
        # larger Hyderabad in India. Split the qualifier off, search the bare name, and
        # prefer a hit whose country or region matches what the caller said.
        bare, qualifier = _split_qualifier(query)
        qualifier = qualifier or country_code

        errors: list[str] = []
        for provider in self.providers():
            if Section.GEOCODE not in provider.meta.capabilities:
                continue
            geocode = getattr(provider, "geocode", None)
            if geocode is None:
                continue
            try:
                results = await geocode(bare, limit=10 if qualifier else 1)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{provider.meta.id}: {exc}")
                continue
            if results:
                return _best_match(results, qualifier) or results[0]
        raise ValueError(f"could not resolve {query!r}"
                         + (f" ({'; '.join(errors)})" if errors else ""))

    async def _infer_timezone(self, point: GeoPoint) -> str:
        """Ask the geocoder for the timezone of a bare coordinate."""
        for provider in self.providers():
            geocode = getattr(provider, "geocode", None)
            if geocode is None:
                continue
            try:
                results = await geocode(f"{point.lat:.3f},{point.lon:.3f}", limit=1)
            except Exception:  # noqa: BLE001
                continue
            if results and results[0].timezone:
                return results[0].timezone
        # Last resort: a longitude-based guess, flagged by its Etc/ name.
        return f"Etc/GMT{'+' if point.lon < 0 else '-'}{max(0, min(12, int(abs(point.lon) / 15)))}"

    async def _reverse_geocode(self, point: GeoPoint) -> GeoPoint | None:
        for provider in self.providers():
            reverse = getattr(provider, "reverse_geocode", None)
            if reverse is None:
                continue
            try:
                return await reverse(point)
            except Exception:  # noqa: BLE001
                continue
        return None

    # --- main entry point --------------------------------------------------
    async def bundle(self, loc: GeoPoint, *, want: set[str] | None = None,
                     hours: int | None = None, days: int | None = None,
                     provider_ids: Iterable[str] | None = None,
                     include_raw: bool = False) -> WeatherBundle:
        want = set(want or WANT_ALL)
        hours = max(1, min(hours or self.settings.default_hours, self.settings.max_hours))
        days = max(1, min(days or self.settings.default_days, self.settings.max_days))
        if Section.ASTRO in want:
            pass  # astronomy is always computed locally below
        providers, skipped = self.select(want, loc.country_code, provider_ids)

        payloads, refs, errors = await self._fan_out(providers, loc, want, hours, days)

        bundle = WeatherBundle(location=loc, generated_at=datetime.now(timezone.utc))
        bundle.warnings.extend(skipped)

        consensus = Consensus(
            providers_used=[p.provider for p in payloads],
            providers_failed=[f"{pid}: {msg}" for pid, msg in errors.items()],
        )

        ordered = sorted(payloads, key=lambda p: -self._weight(p.provider))

        if Section.CURRENT in want:
            current_rows = [(p.current, self._weight(p.provider), p.provider)
                            for p in ordered if p.current]
            bundle.current, agreements, disagreements = self._merge_section(
                [row[0] for row in current_rows], [row[1] for row in current_rows],
                [row[2] for row in current_rows])
            for agreement in agreements:
                agreement.field = f"current.{agreement.field}"
            consensus.fields.extend(agreements)
            consensus.disagreements.extend(disagreements)

        if Section.HOURLY in want:
            bundle.hourly, agreements, disagreements = self._merge_hours(ordered, hours)
            consensus.fields.extend(agreements)
            consensus.disagreements.extend(disagreements)

        if Section.DAILY in want:
            bundle.daily, agreements, disagreements = self._merge_days(ordered, days)
            consensus.fields.extend(agreements)
            consensus.disagreements.extend(disagreements)

        if Section.AIR in want:
            bundle.air_quality, agreements = self._merge_air(ordered)
            for agreement in agreements:
                agreement.field = f"air.{agreement.field}"
            consensus.fields.extend(agreements)

        if Section.MARINE in want:
            marine = next((p.marine for p in ordered if p.marine), None)
            bundle.marine = marine

        if Section.ALERTS in want:
            bundle.alerts = self._merge_alerts(ordered)

        bundle.sources = refs
        for payload in payloads:
            bundle.warnings.extend(payload.warnings)
        replayed = [p.provider for p in payloads if p.fixture]
        if replayed:
            bundle.warnings.insert(0, "fixture replay: "
                                   + ", ".join(sorted(replayed))
                                   + " answered from recorded sample payloads, not live data")

        # Astronomy: always local, always present.
        if Section.ASTRO in want:
            bundle.astro = self._astro(loc, days)
            bundle.daily = self._attach_astro(bundle.daily, bundle.astro)
            declared = next((p.astro for p in ordered if p.astro), [])
            if declared:
                delta = self._astro_delta(bundle.astro, declared)
                if delta:
                    consensus.notes.append(delta)

        if Section.DAILY in want and bundle.daily and bundle.astro:
            consensus.notes.append(
                f"astronomy solved locally (NOAA/Meeus) for {loc.timezone or 'UTC'}; "
                f"{len(bundle.astro)} day(s)")

        consensus.notes.extend(self._consensus_notes(providers, payloads, errors))
        bundle.consensus = consensus
        if include_raw:
            for payload in payloads:
                if payload.raw_url:
                    bundle.raw_refs[payload.provider] = payload.raw_url
        return bundle

    def _weight(self, provider_id: str) -> float:
        cls = BY_ID.get(provider_id)
        return cls.meta.weight if cls else 0.5

    async def _fan_out(self, providers: list[Provider], loc: GeoPoint, want: set[str],
                       hours: int, days: int):
        """Query every provider at once; keep whatever answers within the deadline."""
        async def run(provider: Provider) -> tuple[Provider, ProviderPayload | Exception]:
            try:
                payload = await asyncio.wait_for(
                    provider.fetch(loc, want, hours=hours, days=days),
                    timeout=self.settings.timeout_s * 3)
                return provider, payload
            except Exception as exc:  # noqa: BLE001 - one provider must not sink the response
                return provider, exc

        results = await asyncio.gather(*(run(p) for p in providers))
        payloads: list[ProviderPayload] = []
        refs: list[ProviderRef] = []
        errors: dict[str, str] = {}
        for provider, outcome in results:
            if isinstance(outcome, Exception):
                message = self._describe_error(outcome, provider.meta.id)
                errors[provider.meta.id] = message
                refs.append(provider.ref(ok=False, error=message))
                continue
            payload = outcome
            payloads.append(payload)
            refs.append(provider.ref(ok=True, latency_ms=payload.latency_ms,
                                     sections=payload.sections, cached=payload.cached,
                                     fixture=payload.fixture))
        return payloads, refs, errors

    @staticmethod
    def _describe_error(exc: Exception, provider_id: str = "") -> str:
        if isinstance(exc, asyncio.TimeoutError):
            return "timed out"
        text = str(exc) or type(exc).__name__
        # UpstreamError already carries "provider: " in its message; don't double it.
        prefix = f"{provider_id}: "
        return text[len(prefix):] if provider_id and text.startswith(prefix) else text

    # --- section merging ---------------------------------------------------
    def _merge_models(self, models: list[Model], weights: list[float],
                      labels: Sequence[str] | None = None,
                      *, key: str | None = None) -> MergeResult:
        """Generic field-by-field merge across equivalent models."""
        if not models:
            return MergeResult(models[0])
        weights = weights[:len(models)]
        labels = list(labels or [f"source_{i}" for i in range(len(models))])
        first = models[0]
        merged: dict[str, Any] = {}
        agreements: list[FieldAgreement] = []
        disagreements: list[str] = []

        for name, info in type(first).model_fields.items():
            if name == key:
                merged[name] = getattr(first, name)
                continue
            pairs = [(getattr(m, name), w) for m, w in zip(models, weights)
                     if getattr(m, name, None) is not None]
            if not pairs:
                merged[name] = None
                continue
            values = [v for v, _ in pairs]

            if isinstance(values[0], ConditionInfo):
                codes = [v.code for v in values]
                winner = self._merge_conditions_weighted([(v.code, w) for v, w in pairs])
                merged[name] = ConditionInfo.make(winner, system="merged")
                if len(set(codes)) > 1:
                    disagreements.append("condition: " + ", ".join(
                        c.value for c in sorted(set(codes), key=str)))
                continue

            if isinstance(values[0], bool):
                merged[name] = sum(w for v, w in pairs if v) >= sum(w for v, w in pairs) / 2
                continue

            if _is_number(values[0]):
                numeric_pairs = [(float(v), w) for v, w in pairs]
                if name == "wind_dir_deg":
                    merged[name] = round(_circular_mean(numeric_pairs) or 0.0, 1)
                    continue
                tolerance = TOLERANCES.get(name, DEFAULT_TOLERANCE)
                value, spread = _weighted_mean(numeric_pairs, tolerance)
                merged[name] = None if value is None else round(value, 2)
                if len(numeric_pairs) > 1:
                    spread, agreement = _agreement(name, [v for v, _ in numeric_pairs])
                    agreements.append(FieldAgreement(
                        field=name, value=merged[name], spread=round(spread, 2),
                        agreement=agreement, n=len(numeric_pairs),
                        values={labels[i]: round(float(v), 2)
                                for i, (v, _) in enumerate(numeric_pairs)}))
                    if agreement < 0.4:
                        disagreements.append(
                            f"{name}: " + ", ".join(f"{v:g}" for v, _ in numeric_pairs))
                continue

            if isinstance(values[0], datetime):
                merged[name] = max(v for v in values) if "time" not in name else min(
                    v for v in values)
                continue

            if isinstance(values[0], str):
                merged[name] = max(pairs, key=lambda pair: pair[1])[0]
                continue

            merged[name] = values[0]

        return MergeResult(type(first)(**merged), agreements, disagreements)

    def _merge_conditions_weighted(self, pairs: Sequence[tuple[Condition, float]]) -> Condition:
        scores: dict[Condition, float] = {}
        for code, weight in pairs:
            if code is Condition.UNKNOWN:
                continue
            scores[code] = scores.get(code, 0.0) + weight
        if not scores:
            return Condition.UNKNOWN
        top = max(scores.values())
        tied = [code for code, score in scores.items() if score == top]
        return max(tied, key=lambda c: c.severity)

    def _merge_section(self, models: list[Model], weights: list[float],
                       labels: Sequence[str] | None = None):
        if not models:
            return None, [], []
        result = self._merge_models(models, weights, labels)
        return result.model, result.agreements, result.disagreements

    def _merge_hours(self, payloads: list[ProviderPayload], hours: int):
        buckets: dict[datetime, list[tuple[Hour, float, str]]] = {}
        for payload in payloads:
            weight = self._weight(payload.provider)
            for hour in payload.hourly:
                # Bucket to the hour in UTC so providers on different offsets align.
                key = hour.time.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
                buckets.setdefault(key, []).append((hour, weight, payload.provider))
        merged: list[Hour] = []
        agreements: list[FieldAgreement] = []
        disagreements: list[str] = []
        for key in sorted(buckets)[:hours]:
            rows = buckets[key]
            result = self._merge_models([row[0] for row in rows],
                                        [row[1] for row in rows],
                                        [row[2] for row in rows], key="time")
            merged.append(result.model)
            agreements.extend(a for a in result.agreements
                              if a.field in {"temp_c", "precip_prob_pct", "wind_kph"})
            if result.disagreements:
                stamp = key.strftime("%H:%MZ")
                disagreements.extend(f"hourly {stamp} {text}" for text in result.disagreements)
        return merged, _summarise_agreements(agreements, "hourly"), disagreements[:12]

    def _merge_days(self, payloads: list[ProviderPayload], days: int):
        buckets: dict[Date, list[tuple[Day, float, str]]] = {}
        for payload in payloads:
            weight = self._weight(payload.provider)
            for day in payload.daily:
                buckets.setdefault(day.date, []).append((day, weight, payload.provider))
        merged: list[Day] = []
        agreements: list[FieldAgreement] = []
        disagreements: list[str] = []
        for key in sorted(buckets)[:days]:
            rows = buckets[key]
            result = self._merge_models([row[0] for row in rows],
                                        [row[1] for row in rows],
                                        [row[2] for row in rows], key="date")
            merged.append(result.model)
            agreements.extend(a for a in result.agreements
                              if a.field in {"temp_max_c", "temp_min_c", "precip_prob_pct",
                                             "wind_max_kph"})
            if result.disagreements:
                disagreements.extend(f"{key.isoformat()} {text}"
                                     for text in result.disagreements)
        return merged, _summarise_agreements(agreements, "daily"), disagreements[:8]

    def _merge_air(self, payloads: list[ProviderPayload]):
        rows = [(p.air_quality, self._weight(p.provider), p.provider)
                for p in payloads if p.air_quality]
        if not rows:
            return None, []
        result = self._merge_models([r[0] for r in rows], [r[1] for r in rows],
                                    [r[2] for r in rows])
        return result.model, result.agreements

    @staticmethod
    def _merge_alerts(payloads: list[ProviderPayload]) -> list[Alert]:
        seen: dict[str, Alert] = {}
        severity_rank = {"extreme": 4, "severe": 3, "moderate": 2, "minor": 1, "unknown": 0}
        for payload in payloads:
            for alert in payload.alerts:
                key = "".join(ch for ch in alert.title.lower() if ch.isalnum())[:60]
                existing = seen.get(key)
                if existing is None:
                    seen[key] = alert
                    continue
                # Same event from two providers: keep the more severe, merge areas.
                if severity_rank.get((alert.severity or "").lower(), 0) > \
                        severity_rank.get((existing.severity or "").lower(), 0):
                    alert.areas = sorted(set(alert.areas) | set(existing.areas))
                    seen[key] = alert
                else:
                    existing.areas = sorted(set(existing.areas) | set(alert.areas))
        ordered = sorted(seen.values(),
                         key=lambda a: (-severity_rank.get((a.severity or "").lower(), 0),
                                        a.expires or datetime.max.replace(tzinfo=timezone.utc)))
        return ordered[:25]

    # --- astronomy ---------------------------------------------------------
    @staticmethod
    def _astro(loc: GeoPoint, days: int) -> list[Astro]:
        tz = resolve_tz(loc.timezone)
        return astro_range(datetime.now(tz).date(), days, loc.lat, loc.lon, tz)

    @staticmethod
    def _attach_astro(daily: list[Day], astro: list[Astro]) -> list[Day]:
        by_date = {a.date: a for a in astro}
        for day in daily:
            found = by_date.get(day.date)
            if not found:
                continue
            # The local solver wins: it is deterministic, auditable and does not
            # depend on a publisher's rendering. A provider's own values only fill a
            # gap the solver could not compute (polar day/night edge cases).
            day.sunrise = found.sunrise or day.sunrise
            day.sunset = found.sunset or day.sunset
            day.day_length_seconds = found.day_length_seconds or day.day_length_seconds
            day.moonrise = found.moonrise or day.moonrise
            day.moonset = found.moonset or day.moonset
            day.moon_phase_name = found.moon_phase_name or day.moon_phase_name
            day.moon_illumination = found.moon_illumination or day.moon_illumination
        return daily

    @staticmethod
    def _astro_delta(local: list[Astro], declared: list[Astro]) -> str | None:
        if not local or not declared:
            return None
        mine = local[0]
        theirs = declared[0]
        if not (mine.sunrise and theirs.sunrise):
            return None
        difference = abs((mine.sunrise - theirs.sunrise).total_seconds()) / 60.0
        if difference >= 10:
            return (f"sunrise disagreement: local solver {mine.sunrise:%H:%M} vs "
                    f"provider {theirs.sunrise:%H:%M} ({difference:.0f} min)")
        return None

    # --- diagnostics -------------------------------------------------------
    def _consensus_notes(self, providers: list[Provider], payloads: list[ProviderPayload],
                         errors: dict[str, str]) -> list[str]:
        notes: list[str] = []
        if not payloads:
            notes.append("no provider returned data; serving astronomy only")
        for pid, reason in errors.items():
            notes.append(f"{pid} failed: {reason}")
        multi = [p.provider for p in payloads if p.has_anything()]
        if len(multi) > 1:
            notes.append(f"merged {len(multi)} independent sources: {', '.join(multi)}")
        return notes

    async def raw(self, provider_id: str, loc: GeoPoint, *, want: set[str] | None = None,
                  hours: int | None = None, days: int | None = None) -> dict:
        """Return one provider's payload verbatim-ish, for RE work and debugging."""
        if provider_id not in BY_ID:
            raise ValueError(f"unknown provider {provider_id!r}")
        provider = BY_ID[provider_id](self.client, self.settings)
        ok, reason = provider.available()
        if not ok:
            throw = Unsupported(reason or "unavailable")
            raise throw
        payload = await provider.fetch(loc, set(want or WANT_ALL),
                                       hours=hours or self.settings.default_hours,
                                       days=days or self.settings.default_days)
        from dataclasses import asdict
        return _jsonable(asdict(payload))


__all__ = ["Engine", "MergeResult", "TOLERANCES", "WANT_ALL"]
