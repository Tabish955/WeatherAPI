# WeatherAPI

**A working weather API out of the box, and one schema over ten publishers when you want
them — with the disagreements left visible.**

Open-Meteo is the default source: public, documented, key-free, CC BY 4.0, and the only
publisher here that can be used as-is without scraping anyone's markup. One command gives
you a running API with real forecast, hourly, daily, air quality, marine, astronomy and
history data:

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"

weatherapi serve                       # http://localhost:8080 — real data, no keys
```

That is the whole setup. Then:

```bash
curl -s 'localhost:8080/v1/forecast?q=Hyderabad, Pakistan&days=7&hours=24' | jq .current
curl -s 'localhost:8080/v1/history?q=London&start=2026-12-01&end=2026-12-02' | jq .daily
```

Other entry points:

```bash
weatherapi selftest        # offline invariants, no network
weatherapi probe           # ask every enabled publisher what it actually returns
weatherapi serve --demo    # fixture-backed: works with no egress at all
```

`--demo` replays recorded payloads, so it works on a plane, in CI, or in a sandbox with no
outbound internet (which is where this was built — see *Verification* below). The bundled
dashboard notices when it is being served sample data and, if the browser has internet,
fetches Open-Meteo directly and posts the bodies back to `/v1/mirror` for the server to
parse — same adapter, same merge, no sockets on the server.

### Why more than one publisher

Ten publishers give you ten JSON shapes, ten condition vocabularies and ten unit
systems. AccuWeather calls it `WeatherIcon`, the Met Office calls it `W`, MET Norway
calls it `symbol_code` and weather.com calls it `iconCode`. Half of them give wind in
km/h, one in m/s, one in mph. None of them agree what "partly cloudy" means at night.

This project queries them concurrently, normalises everything into one canonical model,
merges field by field, solves the astronomy locally, and **tells you where the sources
disagreed** instead of averaging the disagreement into a plausible-looking lie.

### Adding the other nine publishers

```bash
WEATHERAPI_PROVIDERS=all weatherapi serve          # the whole catalogue
WEATHERAPI_PROVIDERS=open_meteo,met_no,bbc ...     # or pick
```

Without that variable only Open-Meteo runs. The rest scrape HTML or carry a publisher's
own credentials, so they are opt-in: turning them on is a decision you make on purpose
(and `/v1/providers` tells you which of them are currently live).

## Deploying

**Live now** — <https://weatherapi-gray.vercel.app> (docs at `/docs`, self-test at `/v1/selftest`).

**Vercel** — the repo ships with `vercel.json`, `main.py` and `requirements.txt`, so
connecting the repository is the whole setup:

```bash
vercel --prod          # or: import the repo at vercel.com/new
```

* Framework preset: **FastAPI**. `main.py` re-exports the same app the CLI serves, and
  the preset routes every path to it. Do not add a catch-all rewrite to `/api/index.py`:
  a rewrite hands the function its *own* path, so every request arrives as
  `/api/index.py` and 404s. (`/v1/debug/request` shows exactly what the runtime passed.)
* No environment variables are required. Optional: `WEATHERAPI_PROVIDERS=all`,
  `WEATHERAPI_CACHE_ENABLED=0` (see *Configuration*).
* The response cache lands in `/tmp` automatically when `VERCEL` is set, because the
  bundle itself is read-only.
* After a deploy, prove it from outside: `weatherapi verify https://your-app.vercel.app`.

**Anywhere else** — `uvicorn weatherapi.api.app:app --host 0.0.0.0 --port 8080`, or
`weatherapi serve`. It is a plain ASGI app: Docker, Fly, Railway, a Raspberry Pi, all fine.

**In your own website** — see [`docs/INTEGRATION.md`](docs/INTEGRATION.md) for CORS,
copy-paste fetch calls, caching advice, error handling, and a drop-in widget:

```html
<script src="https://your-api.vercel.app/widget.js" data-city="Hyderabad, Pakistan"></script>
```

## What you get

| Surface | What it is |
|---|---|
| `/v1/current` | merged current conditions |
| `/v1/hourly` | merged hourly, aligned across publishers' timezones |
| `/v1/daily` | merged daily forecast with sun & moon attached |
| `/v1/astro` | sunrise, sunset, three twilights, golden hour, moonrise/set, phase — **computed locally** |
| `/v1/alerts` | CAP/severe-weather alerts, deduped across sources |
| `/v1/air` | AQI (US/EU), six pollutants, six pollens |
| `/v1/forecast` | the whole bundle, sections selectable |
| `/v1/aggregate` | the bundle **plus** the merge arithmetic: per-field spread and agreement |
| `/v1/providers` | the capability matrix, licences and evidence class per source |
| `/v1/geocode` | place search |
| `/v1/history` | observed past weather from the reanalysis archive (1940 → ~5 days ago) |
| `/v1/plan/{provider}` | the upstream URLs a request *would* fetch, for clients that can reach them |
| `POST /v1/mirror` | run a normal request over bodies the caller fetched — same parser, different socket |
| `/v1/raw/{provider}` | one publisher's payload, unmerged — for reverse-engineering work |
| `/v1/selftest` | runs every endpoint in-process and reports pass/fail, with content assertions |
| `/widget.js` | a drop-in embeddable card, no dependencies |
| `/` | a dashboard that renders all of it |

```bash
curl -s 'localhost:8080/v1/current?q=Hyderabad, Pakistan&units=metric' | jq .current
curl -s 'localhost:8080/v1/forecast?lat=25.396&lon=68.378&units=uk&days=7' | jq .daily[0]
curl -s 'localhost:8080/v1/aggregate?q=London' | jq '.consensus.fields[] | select(.field=="current.temp_c")'
curl -s 'localhost:8080/v1/astro?q=Tromso&lat=69.65&lon=18.96&days=2' | jq .astro[0].sun
curl -s 'localhost:8080/v1/history?q=London&start=2026-12-01&end=2026-12-02&include=hourly' | jq .daily
```

## Anatomy of a response

```json
{
  "location": {"name": "London", "label": "London, England, United Kingdom",
               "latitude": 51.5085, "longitude": -0.1257, "timezone": "Europe/London"},
  "units": {"system": "metric", "temperature": "°C", "wind_speed": "km/h",
            "pressure": "hPa", "precipitation": "mm", "distance": "km"},
  "current": {
    "temperature": 11.3, "feels_like": 10.4, "humidity": 77.8,
    "wind": {"speed": 14.9, "gust": 27.1, "direction": 229.4, "compass": "SW", "beaufort": 3},
    "condition": {"code": "cloudy", "label": "Cloudy", "icon": "cloudy",
                  "raw": 7, "raw_system": "weather_com"}
  },
  "daily": [{"date": "2024-06-21", "temperature": {"max": 21.2, "min": 11.4},
             "sun": {"sunrise": "2024-06-21T04:43:11+01:00", "sunset": "2024-06-21T21:21:39+01:00"},
             "moon": {"phase": "full", "illumination": 0.9964}}],
  "sources": [
    {"id": "met_no", "name": "MET Norway (yr.no)", "ok": true, "latency_ms": 142.3,
     "attribution": "Weather data from MET Norway (NLOD / CC BY 4.0)"},
    {"id": "accuweather", "name": "AccuWeather", "ok": false,
     "error": "accuweather: page contained no recognisable embedded forecast state"}
  ],
  "consensus": {
    "providers_used": ["open_meteo", "met_no", "weather_com", "bbc", "msn"],
    "fields": [{"field": "temp_c", "value": 11.34, "spread": 3.2, "agreement": 0.0,
                "n": 5, "values": {"open_meteo": 11.4, "met_no": 11.8, "weather_com": 11.0}}],
    "disagreements": ["temp_c: 14.2, 11.4, 11, 11, 12"],
    "notes": ["astronomy solved locally (NOAA/Meeus) for Europe/London"]
  }
}
```

Every number can be traced: `sources[]` says who answered and how fast, `consensus`
says how much they disagreed, and `/v1/raw/{provider}` shows the untranslated payload.

## Publishers

Enabled with no configuration (`WEATHERAPI_PROVIDERS` unset = `open_meteo` only):

| Provider | Auth | Sections | Merge weight | Evidence |
|---|---|---|---|---|
| **Open-Meteo** (default) | none | current, hourly, daily, air, marine, geocode, **history** | 1.00 | verified live² |

Opt-in via `WEATHERAPI_PROVIDERS=all` or an explicit list:

| Provider | Auth | Sections | Merge weight | Evidence |
|---|---|---|---|---|
| Open-Meteo | none | see above | 1.00 | observed |
| MET Norway (yr.no) | none¹ | current, hourly, daily | 1.00 | observed |
| NOAA / NWS | none | current, hourly, daily, alerts (US only) | 1.00 | observed |
| Met Office (DataPoint) | publishable key | current, hourly, daily (UK) | 0.95 | observed |
| weather.com / WU | publishable key | current, hourly, daily, alerts, PWS | 0.90 | observed |
| AccuWeather | publishable key or licence | current, hourly, daily | 0.90 | observed/inferred |
| BBC Weather | publishable locator key | current, hourly, daily | 0.80 | observed |
| MSN Weather | publishable key | current, hourly, daily, alerts, astro | 0.80 | observed |
| Timeanddate.com | none (HTML) | astro cross-check | 0.60 | inferred |
| Yahoo Weather | OAuth 1.0a | — | 0.50 | degraded² |

¹ requires an identifying `User-Agent` with contact details, which we send.
² Yahoo's public weather API was retired in January 2019; the adapter reports that
honestly rather than pretending. See `docs/ENDPOINTS.md`.

Per-provider details — endpoints, parameters, quirks, unit traps and the evidence for
each claim — are in **[docs/ENDPOINTS.md](docs/ENDPOINTS.md)**. The engineering decisions
are in **[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)**.

## Units

`units=metric` (°C, km/h, hPa, mm, km) · `units=imperial` (°F, mph, inHg, in, mi) ·
`units=uk` (°C with mph — the Met Office/BBC convention) · `units=scientific` (°C, m/s).

Everything is stored canonically in Celsius / km/h / hPa / mm and converted exactly once,
at the edge. Field names inside the engine carry their unit (`temp_c`, `wind_kph`), so a
unit bug is visible in a diff rather than hidden in a comment.

## Astronomy, computed not scraped

Sun and moon are solved in-process with NOAA's solar algorithm and Meeus' lunar
ephemeris. No key, no HTML, no rate limit — and it stays correct when a publisher
redesigns its page.

| Check | Published | This engine |
|---|---|---|
| London, 21 Jun 2024 | 04:43 / 21:21 | 04:43 / 21:21 |
| London, 21 Dec 2024 | 08:04 / 15:53 | 08:04 / 15:53 |
| Sydney, 21 Dec 2024 | 05:41 / 20:05 | 05:40 / 20:05 |
| Singapore, 20 Mar 2024 | 07:07 / 19:16 | 07:08 / 19:15 (within 1 min) |
| Tromsø, 21 Jun 2024 | midnight sun | `polar_day: true`, `sunrise: null` |
| Full moon, 22 Jun 2024 01:08 UTC | ~100% lit | 99.6%, phase `full` |

Beyond sunrise/sunset it also returns civil/nautical/astronomical twilight, golden hour,
blue hour, solar noon, maximum solar altitude, moonrise/moonset, phase angle and
illumination.

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `WEATHERAPI_OFFLINE` | `0` | fixtures only, no sockets |
| `WEATHERAPI_FIXTURE_FALLBACK` | `0` | on network failure, replay a fixture instead of erroring |
| `WEATHERAPI_PROVIDERS` | *unset* → Open-Meteo only | `all`, or a list like `open_meteo,met_no,bbc` |
| `WEATHERAPI_DEFAULT_PROVIDERS` | `open_meteo` | the fan-out set when the above is unset |
| `WEATHERAPI_CACHE` | `.cache/weatherapi.sqlite3` | response cache path |
| `WEATHERAPI_TTL_CURRENT` | `600` | seconds |
| `WEATHERAPI_TIMEOUT` | `8` | per-request seconds |
| `WEATHERAPI_PER_HOST_CONCURRENCY` | `4` | politeness cap per host |
| `ACCUWEATHER_API_KEY` | — | use the licensed API instead of the web surface |
| `METOFFICE_API_KEY` | sample key | DataPoint key |
| `YAHOO_CLIENT_ID` / `YAHOO_CLIENT_SECRET` | — | enables the Yahoo RSS attempt |
| `WEATHERAPI_UA` / `WEATHERAPI_CONTACT` | project URL | the User-Agent we send |

## Verification — read this bit

Two tiers, and they are not the same tier.

**Open-Meteo is verified against the live service.** Every parameter name the adapter
sends was exercised against the real endpoints, and genuine responses are committed in
`fixtures/captured/` (`MANIFEST.md` records the exact URLs). `tests/test_open_meteo_live.py`
runs the production parser over those bytes and asserts what the service actually
reported — 25.3 °C, 1016.5 hPa, wind 107°, sunset 17:47, US AQI 147, 0.48 m swell,
Hyderabad resolving to Telangana. As a bonus the two implementations of astronomy
agree: Open-Meteo serves sunrise 06:42 / sunset 17:47 for Hyderabad, and the local
NOAA solver lands within two minutes of both.

**The other nine adapters are not.** They were written in an environment with no
outbound route to any weather host, against shape-accurate fixtures
(`fixtures/README.md`), and `docs/ENDPOINTS.md` labels each claim **observed**,
**derived** or **inferred** rather than implying uniform certainty. They do not run
until you enable them, and `probe` is how you find out what they really return:

```bash
WEATHERAPI_PROVIDERS=all weatherapi probe --record --query London
```

## Tests

```bash
python -m pytest -q        # 144 tests, hermetic, ~1 s
weatherapi selftest        # 12 invariant checks, no pytest needed
```

The suite opens no sockets. It covers the canonical schema, unit algebra, the condition
crosswalk, one contract test per adapter, the merge arithmetic (outlier rejection,
circular mean, tie-breaks), the HTTP surface, an astronomy comparison against published
almanac times, and — for Open-Meteo — a comparison against responses the service really
sent.

## Layout

```
weatherapi/
  core/        models · codes · units · astro · http · cache · mirror · aggregate · render
  providers/   open_meteo · met_no · nws · weather_com · bbc · metoffice · msn
               · accuweather · timeanddate · yahoo  + registry
  api/         FastAPI app
  cli.py       serve · providers · probe · get · astro · selftest
web/           the dashboard (single file, no build step)
fixtures/
  captured/    real responses from Open-Meteo, committed, with a manifest
  <provider>/  generated shape-accurate payloads for the other nine
docs/          ENDPOINTS.md (the RE dossier) · ARCHITECTURE.md
tests/         codes · units/astro · providers · open-meteo-live · aggregate · api
```

## Legal, in one paragraph

Open-Meteo — the source that runs by default — is free for non-commercial use under
CC BY 4.0 and asks only for attribution and fair use; their commercial tier exists if you
need it. The other nine are a different matter. Every endpoint they use is reachable by
an anonymous browser GET; the identifiers are
publishable application keys that ship in the vendors' own clients, not user
credentials. Nothing bypasses authentication, paywalls or CAPTCHAs, and the code
rate-limits itself. That said: **some of these sources do not permit redistribution**
(timeanddate and the AccuWeather web surface in particular), and several expect you to
license their official API for commercial use. Read `docs/ENDPOINTS.md` and the
individual terms before shipping this commercially. Attributions travel with every
response in `sources[]` — keep them there.

MIT licensed.
