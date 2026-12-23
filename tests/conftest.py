"""Test configuration: offline fixtures, isolated cache, no network anywhere."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


@pytest.fixture(scope="session", autouse=True)
def _offline_environment():
    """Pin the whole session to fixtures so CI never touches the internet."""
    os.environ["WEATHERAPI_OFFLINE"] = "1"
    os.environ["WEATHERAPI_CACHE_ENABLED"] = "0"
    os.environ.setdefault("WEATHERAPI_FIXTURES", str(ROOT / "fixtures"))
    from weatherapi import fixtures_builder
    from weatherapi.core.config import reset_settings

    fixtures_builder.ensure_fresh()
    reset_settings()
    yield
    reset_settings()


@pytest.fixture()
def settings():
    from weatherapi.core.config import get_settings
    return get_settings()


@pytest.fixture()
async def engine(settings):
    from weatherapi.core.aggregate import Engine
    from weatherapi.core.http import HttpClient

    instance = Engine(HttpClient(settings, None), settings)
    yield instance
    await instance.aclose()


@pytest.fixture()
def london():
    from weatherapi.core.models import GeoPoint

    return GeoPoint(name="London", country="United Kingdom", country_code="GB",
                    lat=51.5074, lon=-0.1278, timezone="Europe/London",
                    ids={"metoffice": "3772"})
