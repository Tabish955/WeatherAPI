# Architecture

```
                    ┌──────────────────────────────────────────────┐
   HTTP clients ───▶│  FastAPI  /v1/forecast /v1/current /v1/astro │
                    │           /v1/raw/{provider}  /v1/providers  │
                    └──────────────────────┬───────────────────────┘
                                           │
                                     ┌─────▼─────┐
                                     │  render   │  units converted once, here
                                     └─────┬─────┘
                                           │
                                     ┌─────▼─────┐
                                     │ aggregator│  fan-out · merge · consensus
                                     └──┬─────┬──┘
                        ┌───────────────┘     └───────────────┐
                 ┌──────▼──────┐                       ┌──────▼──────┐
                 │  providers  │ 10 adapters           │    astro    │
                 │  (translate)│                       │ (compute)   │
                 └──────┬──────┘                       └─────────────┘
                        │
                 ┌──────▼──────┐
                 │   http      │ retries · breaker · conditional GET
                 └──────┬──────┘
                 ┌──────▼──────┐
                 │   cache     │ SQLite, TTL + ETag
                 └─────────────┘
```

## The one rule

**Canonical units everywhere inside, converted once at the edge.**

A `Current.temp_c` is always Celsius. `wind_kph` is always km/h. `precip_mm` is always
millimetres. This is enforced by the field names themselves, so a reviewer can catch a
unit bug by reading a diff. `weatherapi/core/render.py` is the *only* module that
converts, and `tests/test_api.py::test_units_are_converted_at_the_edge_only` pins that
metric and imperial answers differ by exactly 9/5.

## Layers

### `core/models.py` — the canonical schema
Pydantic models: `GeoPoint`, `Current`, `Hour`, `Day`, `Astro`, `Alert`, `AirQuality`,
`Marine`, `Consensus`, `WeatherBundle`. `ConditionInfo` carries the normalised code
*plus* the publisher's raw value, so nothing is lost in translation.

### `core/codes.py` — the Rosetta stone
Five condition vocabularies → 30 canonical codes, each with a stable icon slug, a label,
a group and a severity rank. Ties in a merge go to the more severe reading, because
under-warning is the more expensive error.

### `core/units.py` — unit algebra + derived meteorology
Conversions plus Beaufort, compass, dew point (Magnus–Tetens), heat index (Rothfusz),
wind chill (Environment Canada), apparent temperature (Steadman), UV categories,
degree-days.

### `core/mirror.py` — the transport is replaceable

`HttpClient` is the only thing in the system that opens a socket. `MirrorClient`
implements the same `get()` interface and answers from a dict of bodies the *caller*
supplied. Everything above that line — adapters, merge, units, rendering — is unaware.

That is what makes two otherwise-awkward things possible:

* `GET /v1/plan/{provider}` asks the adapter for the URLs it would fetch (the adapters
  build them from a single parameter-builder, so the plan cannot drift from reality);
* `POST /v1/mirror` runs a complete request over bodies the caller fetched.

This was built to work around a sandbox with no outbound route, but it is not a test
double: the production parser runs over production bytes. It is also how you would run
this API behind an egress proxy, or record a real upstream response and replay it in a
bug report, without inventing a second code path.

### `core/astro.py` — astronomy without a network call
NOAA's solar position algorithm (declination + equation of time, iterated hour angle)
and Meeus' truncated lunar ephemeris. Covers sunrise/sunset, three twilight bands,
golden hour, blue hour, solar noon, maximum solar altitude, moonrise/moonset, phase
angle and illumination, with polar day/night flagged rather than fudged.

Validated against published almanac times: London solstices reproduce `04:43 / 21:21`
and `08:04 / 15:53` to the minute; Sydney, Singapore, New York and Reykjavík land within
a minute or two; Tromsø returns `polar_day`/`polar_night` with `sunrise: null`.

### `core/http.py` — transport etiquette
* per-host semaphore (4 concurrent by default)
* identifying `User-Agent` with contact details (MET Norway requires it)
* bounded retries with jittered exponential backoff, honouring `Retry-After`
* **circuit breaker** per provider: three failures opens it for 90 s, so a dead upstream
  costs one timeout rather than one per request
* conditional GETs (`If-None-Match` / `If-Modified-Since`) so revalidating is cheap
* fixture record/replay, which is what makes the whole suite hermetic

### `core/cache.py` — SQLite response cache
Keyed by `provider|url?params`, storing body + ETag + Last-Modified + expiry. TTLs are
per section (10 min current, 30 min hourly, 60 min daily, 6 h astronomy, 30 days
geocoding, 5 min alerts). Persistent, so a restart does not stampede the upstreams.

### `providers/*` — translators
Each adapter declares `Meta` (id, brand, site, attribution, licence, auth, regions,
capabilities, weight, rate limit, status, **evidence class**) and implements
`fetch(loc, want, hours, days) -> ProviderPayload`. None of them decides anything.

### `core/aggregate.py` — the judgement
1. **Select** providers by capability, region and availability; record why each was
   skipped.
2. **Fan out** concurrently with `asyncio.gather`; a provider that throws is captured,
   never propagated. A global deadline prevents one slow host from owning the latency.
3. **Bucket** hourly rows by UTC hour and daily rows by local date, so providers on
   different offsets align. Gaps stay gaps — the merger never interpolates an hour into
   existence.
4. **Merge** field by field:
   * numerics → weighted mean with MAD outlier rejection (`_weighted_mean`), because one
     stuck sensor should not move the headline temperature by six degrees
   * `wind_dir_deg` → **circular** mean (`_circular_mean`); 350° and 10° average to 0°,
     not 180°
   * conditions → weighted vote, severity tie-break
   * timestamps → earliest for current, first non-null elsewhere
   * strings → highest-weight source
5. **Score** agreement per field against published tolerances (3 °C temperature, 4 hPa
   pressure, 8 km/h wind, and so on) and record `spread`, `agreement` and the per-source
   values. Disagreements above the tolerance are listed in `consensus.disagreements`.
6. **Compute** astronomy locally and attach it to the daily rows. Provider-supplied
   astronomy is only a witness: if it differs by 10+ minutes it produces a note rather
   than a silent overwrite.
7. **Merge alerts** across providers by title, keeping the more severe severity and
   unioning the areas, then order by severity and expiry.

### `core/render.py` — the edge
Canonical models → the JSON contract: unit-suffixed fields are renamed to plain names
(`temperature`, `wind.speed`, `precipitation.total`) and a `units` block declares what
they mean. Nothing downstream can accidentally treat a Fahrenheit number as Celsius,
because nothing downstream converts anything.

### `providers/open_meteo.py` — forecast, history, air, marine, geocoding

One adapter over four hosts. Each request is described by a parameter builder
(`forecast_params`, `air_params`, `marine_params`, `geocode_params`, `history_params`) so
that `fetch()`, `plan()` and `history()` all call the same URLs. History goes through the
archive host and is parsed by the *same* `_daily`/`_hourly` functions as the forecast,
with `since=None` to disable the "from now onwards" filter.

## Failure semantics

| Situation | Behaviour |
|---|---|
| One provider 500s | Others still answer; `sources[]` marks it failed with the reason |
| One provider is slow | Global deadline; the rest of the response is unaffected |
| Provider changes a field name | Tolerant accessors degrade to `None` or a warning, never a 500 |
| Provider changes a whole payload | Adapter returns no sections + a warning; `/v1/raw/{id}` shows why |
| Every provider is down | Astronomy still ships; `consensus.notes` says so |
| Region unsupported (NWS outside US) | `Unsupported` → recorded as skipped, not an error |

## Testing strategy

| Layer | How it is tested |
|---|---|
| codes | Six tables pinned against real publisher codes + junk-input fuzzing |
| units / derived | Round-trip conversions, boundary values, Beaufort edges |
| astro | Published almanac times, polar cases, phase at known full/new moons |
| providers | Every adapter against a fixture: ranges, unit sanity, array alignment |
| aggregate | Outlier rejection, circular mean, tie-breaks, alert dedupe, gap preservation |
| API | TestClient: shape, sections, units, error codes, raw endpoint |
| fixtures | Auto-regenerated if older than 6 h, so "now-relative" time filters stay valid |

`python -m pytest` runs everything hermetically — no network, no keys, no flakes.

## Extension: adding an eleventh source

1. Write `providers/yours.py` with `Meta` and `fetch()`.
2. Normalise into canonical models — the field names are the units.
3. Map its condition vocabulary in `core/codes.py`.
4. Add `fixtures/yours/*.json` (or record real ones with `weatherapi probe --record`).
5. Register it in `providers/registry.py` and set a merge `weight`.
6. Add an adapter test to `tests/test_providers.py`.

The contract is deliberately boring: a translator, not a decision-maker.
