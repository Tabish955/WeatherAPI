# WeatherAPI

**One schema over ten weather publishers — with the disagreements left visible.**

Ten publishers give you ten JSON shapes, ten condition vocabularies and ten unit
systems. AccuWeather calls it `WeatherIcon`, the Met Office calls it `W`, MET Norway
calls it `symbol_code` and weather.com calls it `iconCode`. Half of them give wind in
km/h, one in m/s, one in mph. None of them agree what "partly cloudy" means at night.

This project queries them concurrently, normalises everything into one canonical model,
merges field by field, solves the astronomy locally, and **tells you where the sources
disagreed** instead of averaging the disagreement into a plausible-looking lie.

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"

weatherapi selftest                    # offline invariants, no network
weatherapi serve --demo                # API + dashboard on :8080, fixture-backed
```

`--demo` runs entirely from recorded fixtures, so it works on a plane, in CI, and in a
sandbox with no egress (which is where this was built — see *Verification* below).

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
| `/v1/raw/{provider}` | one publisher's payload, unmerged — for reverse-engineering work |
| `/` | a dashboard that renders all of it |

```bash
curl -s 'localhost:8080/v1/current?q=Hyderabad, Pakistan&units=metric' | jq .current
curl -s 'localhost:8080/v1/forecast?lat=25.396&lon=68.378&units=uk&days=7' | jq .daily[0]
curl -s 'localhost:8080/v1/aggregate?q=London' | jq '.consensus.fields[] | select(.field=="temp_c")'
curl -s 'localhost:8080/v1/astro?q=Tromso&lat=69.65&lon=18.96&days=2' | jq .astro[0].sun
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

| Provider | Auth | Sections | Merge weight | Evidence |
|---|---|---|---|---|
| Open-Meteo | none | current, hourly, daily, air, marine, geocode | 1.00 | observed |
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
| `WEATHERAPI_PROVIDERS` | — | restrict/choose adapters, e.g. `open_meteo,met_no` |
| `WEATHERAPI_DEFAULT_PROVIDERS` | 8 sources | the default fan-out set |
| `WEATHERAPI_CACHE` | `.cache/weatherapi.sqlite3` | response cache path |
| `WEATHERAPI_TTL_CURRENT` | `600` | seconds |
| `WEATHERAPI_TIMEOUT` | `8` | per-request seconds |
| `WEATHERAPI_PER_HOST_CONCURRENCY` | `4` | politeness cap per host |
| `ACCUWEATHER_API_KEY` | — | use the licensed API instead of the web surface |
| `METOFFICE_API_KEY` | sample key | DataPoint key |
| `YAHOO_CLIENT_ID` / `YAHOO_CLIENT_SECRET` | — | enables the Yahoo RSS attempt |
| `WEATHERAPI_UA` / `WEATHERAPI_CONTACT` | project URL | the User-Agent we send |

## Verification — read this bit

This repository was built in an environment with **no outbound route to any weather
host**. Every adapter that talks to an undocumented endpoint was therefore written
against fixtures, and the fixtures are synthetic-but-shape-accurate
(`fixtures/README.md`). The endpoint dossier labels each claim **observed**,
**derived** or **inferred** instead of implying a uniform certainty.

Close the gap on a machine with egress, in one command:

```bash
weatherapi probe --record --query London    # live status, latency, sections, payloads
```

Then re-run `pytest`. What is already verified without any network: the canonical schema,
unit algebra, condition crosswalk, merge arithmetic, HTTP contract, and astronomy
against published times (`tests/test_units_astro.py`).

## Tests

```bash
python -m pytest -q        # 122 tests, hermetic, ~1 s
weatherapi selftest        # 12 invariant checks, no pytest needed
```

## Layout

```
weatherapi/
  core/        models · codes · units · astro · http · cache · aggregate · render
  providers/   open_meteo · met_no · nws · weather_com · bbc · metoffice · msn
               · accuweather · timeanddate · yahoo  + registry
  api/         FastAPI app
  cli.py       serve · providers · probe · get · astro · selftest
web/           the dashboard (single file, no build step)
fixtures/      shape-accurate payloads + the generator that makes them
docs/          ENDPOINTS.md (the RE dossier) · ARCHITECTURE.md
tests/         codes · units/astro · providers · aggregate · api
```

## Legal, in one paragraph

Every endpoint used here is reachable by an anonymous browser GET; the identifiers are
publishable application keys that ship in the vendors' own clients, not user
credentials. Nothing bypasses authentication, paywalls or CAPTCHAs, and the code
rate-limits itself. That said: **some of these sources do not permit redistribution**
(timeanddate and the AccuWeather web surface in particular), and several expect you to
license their official API for commercial use. Read `docs/ENDPOINTS.md` and the
individual terms before shipping this commercially. Attributions travel with every
response in `sources[]` — keep them there.

MIT licensed.
