#!/usr/bin/env python3
"""Regenerate the fixture set (see fixtures/README.md).

Usage:
    python tools/make_fixtures.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from weatherapi.fixtures_builder import build  # noqa: E402

if __name__ == "__main__":
    paths = build()
    print(f"wrote {len(paths)} fixture files")
