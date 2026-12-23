# Captured payloads

**These are real responses, not generated ones.** Every file here is the verbatim body a
public endpoint returned, stored so the adapters can be tested against the actual shape
and the actual numbers rather than against somebody's idea of them.

| File | Request |
|---|---|
| `open_meteo_forecast_hyderabad.json` | `GET api.open-meteo.com/v1/forecast` — Hyderabad (17.385, 78.4867), `forecast_days=3`, `wind_speed_unit=kmh` |
| `open_meteo_air_hyderabad.json` | `GET air-quality-api.open-meteo.com/v1/air-quality` — same point, AQI + pollen |
| `open_meteo_marine_karachi.json` | `GET marine-api.open-meteo.com/v1/marine` — Karachi (24.86, 67.01), wave + SST |
| `open_meteo_geocode_hyderabad.json` | `GET geocoding-api.open-meteo.com/v1/search?name=Hyderabad&count=3` |
| `open_meteo_archive_london.json` | `GET archive-api.open-meteo.com/v1/archive` — London, 2026-12-01..02, daily + hourly |
| `open_meteo_archive_london_full.json` | same archive call, one day, every history variable the adapter asks for |

Captured 2026-12-23 around 19:45 IST.

## Modifications

Two, both disclosed rather than silently applied:

* `open_meteo_forecast_hyderabad.json` — the `hourly` arrays are **truncated to the first
  24 hours** so the file stays reviewable (the live response covers all three days). Every
  value that remains is exactly as served; `current` and `daily` are untouched.
* JSON is pretty-printed; the wire format is minified. No value was edited.

Everything else is byte-for-byte what came back.

## What they are used for

`tests/test_open_meteo_live.py` runs the real adapter over these payloads and asserts the
numbers the service actually reported — 25.3 °C, 1016.5 hPa, wind 107°, sunset 17:47,
US AQI 147, 0.48 m swell, Hyderabad resolving to Telangana rather than Sindh — so a
regression in the parser shows up as a wrong number, not just a schema mismatch.

## Refreshing them

They are point-in-time snapshots and will age. To replace them with a fresh set:

```bash
python -m weatherapi probe --record --query Hyderabad     # writes fixtures/live/
```

`fixtures/live/` is git-ignored — it is your recording. `fixtures/captured/` is the
committed evidence, and should only change when the upstream contract does.
