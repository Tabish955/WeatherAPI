"""The Vercel entrypoint has to be the same app the tests exercise."""

from __future__ import annotations

import importlib


def test_root_entrypoint_exports_the_shared_app():
    entrypoint = importlib.import_module("main")
    from weatherapi.api.app import app

    assert entrypoint.app is app


def test_entrypoint_serves_a_route_with_its_own_path():
    """Guards the bug this file exists for: a rewrite that ate the caller's path."""
    from fastapi.testclient import TestClient

    from main import app

    with TestClient(app) as client:
        response = client.get("/v1/health")
        assert response.status_code == 200
        assert response.json()["status"] == "ok"
