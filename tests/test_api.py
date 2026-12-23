"""HTTP contract tests.

The API is the product, so its shape is pinned: section names, unit labels, the
provenance block, and the fact that an imperial request is never accidentally answered
in Celsius.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from weatherapi.api.app import app


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as test_client:
        yield test_client


def test_root_serves_the_dashboard(client):
    response = client.get("/")
    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]
    assert "WeatherAPI" in response.text


def test_openapi_and_docs_are_published(client):
    schema = client.get("/openapi.json").json()
    assert schema["info"]["title"] == "WeatherAPI"
    paths = schema["paths"]
    for route in ("/v1/forecast", "/v1/current", "/v1/hourly", "/v1/daily",
                  "/v1/astro", "/v1/alerts", "/v1/air", "/v1/aggregate", "/v1/providers",
                  "/v1/health", "/v1/geocode", "/v1/raw/{provider_id}"):
        assert route in paths
    assert client.get("/docs").status_code == 200


def test_health_reports_cache_and_circuits(client):
    body = client.get("/v1/health").json()
    assert body["status"] == "ok"
    assert body["offline"] is True          # the test session never touches the network
    assert "cache" in body and "circuits" in body


def test_providers_publishes_the_capability_matrix(client):
    body = client.get("/v1/providers").json()
    assert body["count"] >= 9
    by_id = {row["id"]: row for row in body["providers"]}
    assert by_id["accuweather"]["capabilities"]
    assert by_id["nws"]["regions"] == ["us"]
    assert by_id["yahoo"]["available"] is False
    assert "retired" in by_id["yahoo"]["unavailable_reason"]
    for row in body["providers"]:
        assert row["evidence"] in {"observed", "derived", "inferred"}


def test_geocode_returns_renderable_results(client):
    body = client.get("/v1/geocode", params={"q": "London"}).json()
    assert body["results"]
    first = body["results"][0]
    assert first["country_code"] == "GB"
    assert first["timezone"] == "Europe/London"
    assert first["label"].startswith("London")


def test_forecast_has_the_documented_shape(client):
    body = client.get("/v1/forecast",
                      params={"q": "London", "units": "metric", "days": 5, "hours": 8}).json()
    assert set(body) >= {"location", "units", "current", "hourly", "daily", "astro",
                         "alerts", "sources", "consensus", "warnings"}
    assert body["units"]["temperature"] == "°C"
    assert body["units"]["wind_speed"] == "km/h"
    assert len(body["hourly"]) == 8
    assert len(body["daily"]) == 5
    assert len(body["astro"]) == 5
    assert body["current"]["condition"]["icon"]
    assert body["current"]["wind"]["compass"]
    assert body["astro"][0]["sun"]["sunrise"]
    assert body["consensus"]["providers_used"]
    assert all(s["attribution"] for s in body["sources"])


def test_units_are_converted_at_the_edge_only(client):
    metric = client.get("/v1/current", params={"q": "London", "units": "metric"}).json()
    imperial = client.get("/v1/current", params={"q": "London", "units": "imperial"}).json()
    celsius = metric["current"]["temperature"]
    fahrenheit = imperial["current"]["temperature"]
    assert fahrenheit == pytest.approx(celsius * 9 / 5 + 32, abs=0.2)
    assert imperial["units"]["pressure"] == "inHg"
    assert metric["units"]["pressure"] == "hPa"

    uk = client.get("/v1/current", params={"q": "London", "units": "uk"}).json()
    assert uk["units"]["temperature"] == "°C"
    assert uk["units"]["wind_speed"] == "mph"


def test_sections_filter_limits_work_and_payload(client):
    body = client.get("/v1/forecast", params={"q": "London", "sections": "current"}).json()
    assert "current" in body
    assert "hourly" not in body and "daily" not in body


def test_astro_needs_no_provider(client):
    body = client.get("/v1/astro", params={"q": "London", "days": 3}).json()
    assert len(body["astro"]) == 3
    sun = body["astro"][0]["sun"]
    assert sun["sunrise"] and sun["sunset"]
    assert sun["day_length_seconds"] > 0
    assert body["astro"][0]["moon"]["phase"]
    assert body["astro"][0]["computed_locally"] is True


def test_astro_handles_the_arctic(client):
    body = client.get("/v1/astro", params={"lat": 69.6492, "lon": 18.9553,
                                           "tz": "Europe/Oslo", "days": 1})
    assert body.status_code == 200
    # December in Tromso: polar night, no sunrise, and the API says so instead of guessing.
    assert body.json()["astro"][0]["sun"]["polar_night"] is True


def test_aggregate_exposes_the_merge_arithmetic(client):
    body = client.get("/v1/aggregate", params={"q": "London", "days": 3, "hours": 6}).json()
    fields = {f["field"]: f for f in body["consensus"]["fields"]}
    assert "current.temp_c" in fields
    entry = fields["current.temp_c"]
    assert 0 <= entry["agreement"] <= 1
    assert entry["n"] >= 2
    # Hourly and daily agreement are summarised, one row per field, with a bucket count.
    assert "daily.temp_max_c" in fields
    assert fields["hourly.temp_c"]["n"] >= 2


def test_raw_endpoint_returns_one_provider_unmerged(client):
    body = client.get("/v1/raw/open_meteo", params={"q": "London"}).json()
    assert body["provider"] == "open_meteo"
    payload = body["payload"]
    assert payload["sections"]
    assert payload["current"]["temp_c"] is not None


def test_raw_unknown_provider_is_404(client):
    assert client.get("/v1/raw/nope", params={"q": "London"}).status_code == 404


def test_bad_units_and_sections_are_rejected(client):
    assert client.get("/v1/current", params={"q": "London", "units": "kelvin"}).status_code == 400
    assert client.get("/v1/forecast",
                      params={"q": "London", "sections": "snowmen"}).status_code == 400


def test_missing_location_is_a_422(client):
    assert client.get("/v1/current").status_code == 422


def test_half_a_coordinate_is_a_422(client):
    assert client.get("/v1/current", params={"lat": 51.5}).status_code == 422


def test_alerts_and_air_sections(client):
    alerts = client.get("/v1/alerts", params={"q": "London"}).json()
    assert isinstance(alerts["alerts"], list)
    air = client.get("/v1/air", params={"q": "London"}).json()
    if air.get("air_quality"):
        assert air["air_quality"]["pollutants"]["pm2_5"] is not None


def test_coordinates_without_a_name_are_reverse_geocoded(client):
    body = client.get("/v1/forecast", params={"lat": 51.5074, "lon": -0.1278,
                                             "sections": "current"}).json()
    assert body["location"]["latitude"] == pytest.approx(51.5074)
    assert body["location"]["timezone"]
