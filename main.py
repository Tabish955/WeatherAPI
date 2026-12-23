"""Vercel entrypoint.

Vercel's ``fastapi`` preset looks for an ASGI application named ``app`` in an entrypoint
at the project root, then routes *every* path to it -- which is what an API wants, and
what a ``vercel.json`` rewrite to ``/api/index.py`` does not do: the rewrite replaced the
caller's path with the function's own, so every request arrived as ``/api/index.py`` and
404'd. No rewrite here; the preset preserves the path.

The application itself is the same object the CLI serves. There is one app.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from weatherapi.api.app import app  # noqa: E402,F401  (re-exported for the runtime)

__all__ = ["app"]
