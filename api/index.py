"""Vercel entrypoint.

Vercel's Python runtime looks for an ASGI application named ``app`` in a file under
``api/``. This is that file: it adds the repository root to ``sys.path`` (the runtime only
guarantees the function's own directory) and re-exports the same FastAPI application the
CLI serves, so there is exactly one app and no separate serverless variant to drift.

Everything else -- routing, validation, rendering -- is the shared implementation.

One wrinkle is Vercel-specific. ``vercel.json`` rewrites every path onto this file, and a
rewrite can deliver the request with the *function's* path rather than the caller's, which
would make every route look like ``/api/index.py`` and 404. ``_RestorePath`` puts the
caller's path back before the app sees it, taking it from the rewritten path when Vercel
composes one (``/api/index.py/v1/health``) and otherwise from the forwarding headers.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from weatherapi.api.app import app as _app  # noqa: E402

FUNCTION_PATH = "/api/index.py"

# Headers Vercel uses to carry what the browser actually asked for.
PATH_HEADERS = (
    b"x-vercel-original-path",
    b"x-original-path",
    b"x-forwarded-uri",
    b"x-invoke-path",
    b"x-rewrite-url",
)


def _caller_path(scope: dict[str, Any]) -> str | None:
    """What did the client request, before Vercel rewrote it onto this function?"""
    path = scope.get("path") or "/"
    if path.startswith(FUNCTION_PATH):
        tail = path[len(FUNCTION_PATH):]
        if tail:
            return tail if tail.startswith("/") else "/" + tail
    else:
        return path  # the runtime preserved it; nothing to do

    headers = {k.lower(): v for k, v in scope.get("headers") or []}
    for name in PATH_HEADERS:
        value = headers.get(name)
        if value:
            return value.decode("latin-1")
    # Some runtimes keep the query string in scope["query_string"] and rewrite only the
    # path. If the path is exactly the function, "/" is the honest fallback.
    return "/"


async def _dump_scope(scope: dict[str, Any], send: Any) -> None:
    """Reply with the raw ASGI scope. Reaching this proves what Vercel handed over."""
    import json

    flat = {k: v for k, v in scope.items() if k not in {"app", "state", "extensions"}}
    flat["headers"] = {k.decode("latin-1"): v.decode("latin-1")
                       for k, v in (scope.get("headers") or [])}
    for key in ("raw_path", "query_string"):
        if isinstance(flat.get(key), bytes):
            flat[key] = flat[key].decode("latin-1")
    body = json.dumps(flat, default=str, indent=1).encode()
    await send({"type": "http.response.start", "status": 200,
                "headers": [(b"content-type", b"application/json"),
                            (b"cache-control", b"no-store")]})
    await send({"type": "http.response.body", "body": body})


class _RestorePath:
    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") == "http" and b"scope=1" in (scope.get("query_string") or b""):
            await _dump_scope(scope, send)
            return
        if scope.get("type") == "http":
            path = _caller_path(scope)
            if path is not None and path != scope.get("path"):
                scope = {**scope, "path": path, "raw_path": path.encode("latin-1")}
                scope.pop("root_path", None)
        await self.app(scope, receive, send)


app = _RestorePath(_app)
