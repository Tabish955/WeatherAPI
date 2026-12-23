"""Vercel entrypoint.

Vercel's Python runtime looks for an ASGI application named ``app`` in a file under
``api/``. This is that file: it adds the repository root to ``sys.path`` (the runtime only
guarantees the function's own directory) and re-exports the same FastAPI application the
CLI serves, so there is exactly one app and no separate serverless variant to drift.

Everything else -- routing, validation, rendering -- is the shared implementation.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from weatherapi.api.app import app  # noqa: E402,F401  (re-exported for the runtime)

__all__ = ["app"]
