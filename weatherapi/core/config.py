"""Runtime configuration, entirely environment-driven.

Nothing here is a secret by default: the keys below are the *publishable* identifiers
that the vendors' own web clients ship in their JavaScript. They are listed in
``docs/ENDPOINTS.md`` with the evidence for each one. If you have real API credentials,
put them in the environment and they take precedence.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FIXTURE_DIR = Path(os.getenv("WEATHERAPI_FIXTURES", ROOT / "fixtures"))


def _default_cache_path() -> str:
    """Where the SQLite response cache lives.

    Serverless platforms give you exactly one writable directory, and it is not the
    bundle: Vercel and Lambda both mount /tmp for this. Everything else gets the
    repository-local `.cache/`.
    """
    if os.getenv("VERCEL") or os.getenv("AWS_LAMBDA_FUNCTION_NAME") or os.getenv("AWS_EXECUTION_ENV"):
        return "/tmp/weatherapi.sqlite3"
    return str(ROOT / ".cache" / "weatherapi.sqlite3")

DEFAULT_UA = (
    "WeatherAPI/0.1 (multi-source weather normaliser; "
    f"{os.getenv('WEATHERAPI_CONTACT', 'https://github.com/Tabish955/WeatherAPI')})"
)


def _bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, "") or default)
    except ValueError:
        return default


def _float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, "") or default)
    except ValueError:
        return default


@dataclass
class Settings:
    # --- transport ---------------------------------------------------------
    user_agent: str = field(default_factory=lambda: os.getenv("WEATHERAPI_UA", DEFAULT_UA))
    timeout_s: float = field(default_factory=lambda: _float("WEATHERAPI_TIMEOUT", 8.0))
    connect_timeout_s: float = field(
        default_factory=lambda: _float("WEATHERAPI_CONNECT_TIMEOUT", 4.0))
    max_retries: int = field(default_factory=lambda: _int("WEATHERAPI_MAX_RETRIES", 2))
    backoff_base_s: float = field(default_factory=lambda: _float("WEATHERAPI_BACKOFF", 0.35))
    per_host_concurrency: int = field(
        default_factory=lambda: _int("WEATHERAPI_PER_HOST_CONCURRENCY", 4))
    breaker_threshold: int = field(
        default_factory=lambda: _int("WEATHERAPI_BREAKER_THRESHOLD", 3))
    breaker_cooldown_s: float = field(
        default_factory=lambda: _float("WEATHERAPI_BREAKER_COOLDOWN", 90.0))

    # --- caching -----------------------------------------------------------
    cache_path: str = field(default_factory=lambda: os.getenv(
        "WEATHERAPI_CACHE", _default_cache_path()))
    cache_enabled: bool = field(default_factory=lambda: _bool("WEATHERAPI_CACHE_ENABLED", True))
    # Seconds. Upstreams update on their own schedules; polling faster than this is
    # impolite and gets you blocked, so the TTLs are deliberately generous.
    ttl_current_s: int = field(default_factory=lambda: _int("WEATHERAPI_TTL_CURRENT", 600))
    ttl_hourly_s: int = field(default_factory=lambda: _int("WEATHERAPI_TTL_HOURLY", 1800))
    ttl_daily_s: int = field(default_factory=lambda: _int("WEATHERAPI_TTL_DAILY", 3600))
    ttl_astro_s: int = field(default_factory=lambda: _int("WEATHERAPI_TTL_ASTRO", 21600))
    ttl_geocode_s: int = field(default_factory=lambda: _int("WEATHERAPI_TTL_GEOCODE",
                                                            86400 * 30))
    ttl_alerts_s: int = field(default_factory=lambda: _int("WEATHERAPI_TTL_ALERTS", 300))

    # --- behaviour ---------------------------------------------------------
    offline: bool = field(default_factory=lambda: _bool("WEATHERAPI_OFFLINE", False))
    # Off by default: a network failure should be reported, not papered over with
    # sample data. `serve --demo` turns it on together with `offline`.
    fixture_fallback: bool = field(
        default_factory=lambda: _bool("WEATHERAPI_FIXTURE_FALLBACK", False))
    record: bool = field(default_factory=lambda: _bool("WEATHERAPI_RECORD", False))
    enabled_providers: list[str] = field(default_factory=lambda: [
        part.strip() for part in os.getenv("WEATHERAPI_PROVIDERS", "").split(",")
        if part.strip()])
    # Open-Meteo is the default because it is the only publisher in the catalogue that
    # is public, documented, key-free and licensed for exactly this use. The other nine
    # are opt-in: they scrape markup or carry third-party keys, so turning them on is a
    # deliberate act. `WEATHERAPI_PROVIDERS=all` enables the lot.
    default_providers: list[str] = field(default_factory=lambda: [
        part.strip() for part in os.getenv("WEATHERAPI_DEFAULT_PROVIDERS", "open_meteo")
        .split(",") if part.strip()])

    # --- vendor credentials / publishable identifiers ----------------------
    # These are the literals embedded in the vendors' public web clients (see
    # docs/ENDPOINTS.md for the evidence). Override with your own licensed keys.
    msn_api_key: str = field(default_factory=lambda: os.getenv(
        "MSN_API_KEY", "UhJ4G66OjyLbn9mXARgajXLiLw6V75sHnfpU60aJBB"))
    weather_com_key: str = field(default_factory=lambda: os.getenv(
        "WEATHER_COM_API_KEY", "e1f10a1e78da46f5b10a1e78da96f525"))
    metoffice_key: str = field(default_factory=lambda: os.getenv(
        "METOFFICE_API_KEY", "05de1ee8-de70-46aa-9b41-299d4cc60219"))
    bbc_locator_key: str = field(default_factory=lambda: os.getenv(
        "BBC_LOCATOR_KEY", "AGbFAKx58hyjQicdEK6xIJorEhQNKWLa"))
    accuweather_api_key: str = field(
        default_factory=lambda: os.getenv("ACCUWEATHER_API_KEY", ""))
    openweather_key: str = field(default_factory=lambda: os.getenv("OPENWEATHER_API_KEY", ""))
    wunderground_station: str = field(
        default_factory=lambda: os.getenv("WUNDERGROUND_STATION_ID", ""))

    # --- engine defaults ---------------------------------------------------
    default_hours: int = field(default_factory=lambda: _int("WEATHERAPI_HOURS", 48))
    default_days: int = field(default_factory=lambda: _int("WEATHERAPI_DAYS", 10))
    max_days: int = 16
    max_hours: int = 240

    def fixture_dir(self) -> Path:
        return FIXTURE_DIR


_settings: Settings | None = None


def get_settings() -> Settings:
    global _settings
    if _settings is None:
        _settings = Settings()
    return _settings


def reset_settings() -> None:
    """Tests use this after mutating the environment."""
    global _settings
    _settings = None
