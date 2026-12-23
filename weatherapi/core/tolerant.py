"""Tolerant accessors for reverse-engineered JSON.

Undocumented endpoints rename fields without warning (``temp`` -> ``temperature``,
``wx`` -> ``phrase``). A parser tied to exact key names breaks on a Tuesday. These
helpers let an adapter declare *candidates* and degrade honestly instead of raising,
which is the difference between "MSN changed a key" and "the whole API is down".
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Callable, Iterator

_MISSING = object()


def _norm(key: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(key).lower())


def pick(obj: Any, *names: str, default: Any = None) -> Any:
    """Case/underscore-insensitive first match among candidate key names."""
    if not isinstance(obj, dict):
        return default
    normalized = {_norm(k): v for k, v in obj.items()}
    for name in names:
        if name in obj:
            return obj[name]
        value = normalized.get(_norm(name), _MISSING)
        if value is not _MISSING:
            return value
    return default


def has(obj: Any, *names: str) -> bool:
    return pick(obj, *names, default=_MISSING) is not _MISSING


def deep_find(obj: Any, predicate: Callable[[dict], bool], *, max_depth: int = 6) -> dict | None:
    """Breadth-first search for the first dict satisfying `predicate`."""
    queue: list[tuple[Any, int]] = [(obj, 0)]
    while queue:
        node, depth = queue.pop(0)
        if isinstance(node, dict):
            if predicate(node):
                return node
            if depth < max_depth:
                queue.extend((v, depth + 1) for v in node.values())
        elif isinstance(node, list) and depth < max_depth:
            queue.extend((v, depth + 1) for v in node)
    return None


def deep_find_all(obj: Any, predicate: Callable[[dict], bool], *, max_depth: int = 6,
                  limit: int = 200) -> list[dict]:
    found: list[dict] = []
    queue: list[tuple[Any, int]] = [(obj, 0)]
    while queue and len(found) < limit:
        node, depth = queue.pop(0)
        if isinstance(node, dict):
            if predicate(node):
                found.append(node)
            if depth < max_depth:
                queue.extend((v, depth + 1) for v in node.values())
        elif isinstance(node, list) and depth < max_depth:
            queue.extend((v, depth + 1) for v in node)
    return found


def list_of_dicts(obj: Any, *names: str) -> list[dict]:
    """First candidate key whose value is a list of dicts; otherwise []."""
    for name in names:
        value = pick(obj, name)
        if isinstance(value, list) and (not value or isinstance(value[0], dict)):
            return [v for v in value if isinstance(v, dict)]
    return []


def number(value: Any) -> float | None:
    """Coerce numbers, numeric strings ("21", "21°", "21,5"), and string ranges."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, dict):
        for key in ("value", "val", "amount", "metric", "si"):
            if key in value:
                return number(value[key])
        return None
    if isinstance(value, str):
        cleaned = value.strip().replace(",", ".")
        match = re.search(r"-?\d+(?:\.\d+)?", cleaned)
        return float(match.group()) if match else None
    return None


def first_number(obj: Any, *names: str) -> float | None:
    return number(pick(obj, *names))


def parse_dt(value: Any, tz=None) -> datetime | None:
    """Parse ISO-8601, epoch seconds/milliseconds, and Yahoo/AccuWeather style stamps."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        seconds = float(value)
        if seconds > 1e11:      # milliseconds
            seconds /= 1000.0
        try:
            return datetime.fromtimestamp(seconds, tz=timezone.utc).astimezone(tz) if tz \
                else datetime.fromtimestamp(seconds, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    text = str(value).strip()
    if not text:
        return None
    if text.isdigit():
        return parse_dt(int(text), tz)
    # "2024-05-01T07:12:00+0000" and "...+00:00" and "...Z"
    normalised = text.replace("Z", "+00:00")
    if re.search(r"[+-]\d{4}$", normalised):
        normalised = normalised[:-5] + normalised[-5:-2] + ":" + normalised[-2:]
    for candidate in (normalised, normalised.replace(" ", "T")):
        try:
            parsed = datetime.fromisoformat(candidate)
            if parsed.tzinfo is None and tz is not None:
                parsed = parsed.replace(tzinfo=tz)
            return parsed.astimezone(tz) if tz and parsed.tzinfo else parsed
        except ValueError:
            continue
    for fmt in ("%m/%d/%Y %I:%M %p", "%m/%d/%Y %H:%M", "%d/%m/%Y %H:%M", "%H:%M"):
        try:
            parsed = datetime.strptime(text, fmt)
            return parsed.replace(tzinfo=tz) if tz else parsed
        except ValueError:
            continue
    return None


def walk_series(block: dict, key: str) -> Iterator[tuple[int, Any]]:
    """Yield (index, value) for a column-oriented series: ``{"temperature": [1,2,3]}``."""
    series = block.get(key)
    if isinstance(series, list):
        for i, value in enumerate(series):
            yield i, value


def columns(block: dict, *names: str) -> list[float | None]:
    for name in names:
        value = block.get(name)
        if isinstance(value, list):
            return [number(v) for v in value]
    return []


def safe_round(value: Any, digits: int = 2) -> float | None:
    num = number(value)
    return None if num is None else round(num, digits)


__all__ = ["pick", "has", "deep_find", "deep_find_all", "list_of_dicts", "number",
           "first_number", "parse_dt", "walk_series", "columns", "safe_round"]
