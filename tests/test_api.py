"""HTTP contract tests.

The API is the product, so its shape is pinned: section names, unit labels, the
provenance block, and the fact that an imperial request is never accidentally answered
in Celsius.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from weatherapi.api.app import app

CAPTURED = Path(__file__).resolve().parents[1] / "fixtures" / "captured"


def captured(name: str) -> dict:
    return json.loads((CAPTURED / name).read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as test_client:
        yield test_client


def test_root_is_a_json_index(client):
    response = client.get("/")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/json")
    body = response.json()
    assert body["format"] == "json"
    assert body["openapi"] == "/openapi.json"
    paths = {endpoint["path"] for endpoint in body["endpoints"]}
    assert "/v1/current" in paths and "/v1/forecast" in paths


def test_no_docs_ui_is_configured():
    """No rendered surface may be configured at build time, only JSON routes."""
    from fastapi.routing import APIRoute

    assert app.docs_url is None and app.redoc_url is None
    served = {route.path for route in app.routes if isinstance(route, APIRoute)}
    assert not served & {"/docs", "/redoc", "/dashboard", "/widget.js", "/index.html"}
    assert "/openapi.json" == app.openapi_url


def test_no_html_surface_is_served(client):
    """This is an API. Every route answers with data, never a rendered page."""
    for path in ("/docs", "/redoc", "/dashboard", "/widget.js", "/index.html"):
        assert client.get(path).status_code == 404, path


def test_openapi_and_docs_are_published(client):
    schema = client.get("/openapi.json").json()
    assert schema["info"]["title"] == "WeatherAPI"
    paths = schema["paths"]
    for route in ("/v1/forecast", "/v1/current", "/v1/hourly", "/v1/daily",
                  "/v1/astro", "/v1/alerts", "/v1/air", "/v1/aggregate", "/v1/providers",
                  "/v1/health", "/v1/geocode", "/v1/raw/{provider_id}",
                  "/v1/history", "/v1/mirror", "/v1/plan/{provider_id}"):
        assert route in paths
    assert client.get("/docs").status_code == 404      # no HTML UI, by design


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


# --- Open-Meteo is the shipped default --------------------------------------
def test_default_provider_set_is_open_meteo(open_meteo_only):
    """A fresh clone, no keys, no configuration: one keyless source."""
    assert open_meteo_only.default_providers == ["open_meteo"]
    with TestClient(app) as fresh:
        body = fresh.get("/v1/providers").json()
    assert body["enabled"] == ["open_meteo"]
    enabled = {p["id"] for p in body["providers"] if p["enabled"]}
    assert enabled == {"open_meteo"}
    # The catalogue still advertises everything, so opt-in is discoverable.
    assert body["count"] >= 10
    assert "WEATHERAPI_PROVIDERS=all" in body["hint"]


# --- /v1/plan ---------------------------------------------------------------
def test_plan_returns_the_urls_the_adapter_would_call(client):
    body = client.get("/v1/plan/open_meteo",
                      params={"lat": 17.385, "lon": 78.4867, "name": "Hyderabad",
                              "tz": "Asia/Kolkata", "days": 3, "sections": "all"}).json()
    urls = body["urls"]
    assert set(urls) == {"forecast", "air", "marine"}
    forecast = urls["forecast"]
    assert forecast.startswith("https://api.open-meteo.com/v1/forecast?")
    for fragment in ("latitude=17.385", "longitude=78.4867", "forecast_days=3",
                     "wind_speed_unit=kmh", "current=temperature_2m", "daily=weather_code"):
        assert fragment in forecast
    assert urls["air"].startswith("https://air-quality-api.open-meteo.com/v1/air-quality?")
    assert "us_aqi" in urls["air"]
    assert body["location"]["latitude"] == pytest.approx(17.385)


def test_plan_is_501_for_a_provider_with_no_single_url(client):
    response = client.get("/v1/plan/accuweather", params={"q": "London"})
    assert response.status_code == 501
    assert "no single URL" in response.json()["detail"]


def test_plan_unknown_provider_is_404(client):
    assert client.get("/v1/plan/nope", params={"q": "London"}).status_code == 404


# --- /v1/mirror -------------------------------------------------------------
def mirror_body(**overrides) -> dict:
    body = {
        "location": {"name": "Hyderabad", "lat": 17.385, "lon": 78.4867,
                     "timezone": "Asia/Kolkata", "country": "India", "country_code": "IN"},
        "responses": {
            "forecast": captured("open_meteo_forecast_hyderabad.json"),
            "air": captured("open_meteo_air_hyderabad.json"),
        },
        "units": "metric", "days": 3, "hours": 6,
        "sections": "current,hourly,daily,astro,air",
    }
    body.update(overrides)
    return body


def test_mirror_parses_caller_supplied_payloads(client):
    response = client.post("/v1/mirror", json=mirror_body())
    assert response.status_code == 200
    body = response.json()
    current = body["current"]
    assert current["temperature"] == 25.3
    assert current["condition"]["label"] == "Overcast"
    assert current["pressure"] == 1016.5
    assert current["wind"]["speed"] == 8.5
    assert current["wind"]["compass"] == "ESE"
    assert [d["temperature"]["max"] for d in body["daily"]] == [29.0, 27.6, 27.5]
    assert body["air_quality"]["aqi"]["us"] == 147
    assert body["meta"]["transport"] == "mirror"
    assert set(body["meta"]["slots_used"]) == {"forecast", "air"}
    # Astro is solved locally, so it needs no slot at all.
    assert body["astro"][0]["sun"]["sunrise"].startswith("2026-12-23T06:42")


def test_mirror_is_honest_about_missing_slots(client):
    body = client.post("/v1/mirror",
                       json=mirror_body(responses={"air": captured("open_meteo_air_hyderabad.json")}))
    assert body.status_code == 200
    payload = body.json()
    source = payload["sources"][0]
    assert source["ok"] is False
    assert "no body supplied for slot 'forecast'" in source["error"]


def test_mirror_requires_a_location_and_at_least_one_body(client):
    assert client.post("/v1/mirror", json={"responses": {"forecast": {}}}).status_code == 422
    assert client.post("/v1/mirror",
                       json={"location": {"lat": 1, "lon": 2}, "responses": {}}).status_code == 422


def test_mirror_honours_units(client):
    body = client.post("/v1/mirror", json=mirror_body(units="imperial")).json()
    assert body["units"]["temperature"] == "°F"
    assert body["current"]["temperature"] == pytest.approx(77.5, abs=0.05)    # 25.3 °C
    assert body["daily"][0]["temperature"]["max"] == pytest.approx(84.2, abs=0.01)


# --- /v1/history ------------------------------------------------------------
def test_history_reads_the_archive(client):
    body = client.get("/v1/history",
                      params={"lat": 51.5074, "lon": -0.1278, "name": "London",
                              "tz": "Europe/London", "start": "2026-12-01",
                              "end": "2026-12-02", "include": "hourly,astro"}).json()
    assert body["range"] == {"start": "2026-12-01", "end": "2026-12-02", "days": 2}
    assert [d["date"] for d in body["daily"]] == ["2026-12-01", "2026-12-02"]
    first = body["daily"][0]
    assert (first["temperature"]["max"], first["temperature"]["min"]) == (13.0, 10.5)
    assert first["precipitation"]["total"] == 7.8
    assert first["sun"]["sunrise"].startswith("2026-12-01T07:43")
    assert len(body["hourly"]) == 48
    assert len(body["astro"]) == 2
    assert body["source"]["id"] == "open_meteo"


def test_history_rejects_bad_ranges(client):
    base = {"lat": 51.5, "lon": -0.12}
    assert client.get("/v1/history", params={**base, "start": "yesterday"}).status_code == 422
    assert client.get("/v1/history",
                      params={**base, "start": "2026-12-05", "end": "2026-12-01"}).status_code == 422
    assert client.get("/v1/history",
                      params={**base, "start": "1900-01-01", "end": "1900-01-02"}).status_code == 422


# --- browser reachability ---------------------------------------------------
def test_cors_preflight_allows_a_website_to_post(client):
    response = client.options("/v1/mirror", headers={
        "Origin": "https://my-site.example",
        "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "content-type",
    })
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "*"
    assert "POST" in response.headers["access-control-allow-methods"]


def test_every_response_is_cross_origin_readable(client):
    response = client.get("/v1/current", params={"q": "London"},
                          headers={"Origin": "https://my-site.example"})
    assert response.headers["access-control-allow-origin"] == "*"
