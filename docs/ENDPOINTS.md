# Endpoint dossier — what we call, and how sure we are

This is the reverse-engineering record behind every adapter: the surface we use, the
shape it returns, the traps that cost us an hour, and — importantly — **how well the
claim is evidenced**.

## Evidence classes

Every endpoint below carries one:

| Class | Meaning |
|---|---|
| **observed** | Seen in the vendor's own client or in a long-lived, widely used third-party client. Structure confirmed from payloads or from the code that consumes them. |
| **derived** | Inferred from adjacent evidence (a code path that builds the URL, a partial struct definition, a documented sibling). High confidence, not a byte-for-byte confirmation. |
| **inferred** | A working hypothesis: the URL family is right but the exact payload was not available at build time. Always paired with a tolerant parser that refuses to guess. |

### A note you should read before trusting anything here

The adapters in this repository were written and tested inside a sandbox with **no
outbound route to any weather host** — `curl https://api.msn.com` returns `000`, as does
every other one. All network-touching code was therefore built against *fixtures*, and
the fixtures are synthetic-but-shape-accurate (see `fixtures/README.md`).

That is a real limitation and it is stated plainly rather than buried. The verification
tooling exists so you can close the gap in one command on a machine that does have
egress:

```bash
weatherapi probe --record --query London        # every adapter, live, then save
weatherapi probe accuweather --query London      # just the fragile one
curl -s 'localhost:8080/v1/raw/msn?q=London' | jq .   # see exactly what came back
```

What *was* verified end-to-end, with no network involved: the canonical schema, unit
algebra, condition-code crosswalk, the merge arithmetic, the HTTP contract, and the
astronomy solver — which is checked against published almanac times to within a minute
(`tests/test_units_astro.py`).

---

## Open-Meteo — **verified live** · no key · the default source

The floor of the system and, as of this revision, the only source that runs out of the
box: if everything else is unavailable, unlicensed or has been redesigned, this still
answers.

| Surface | URL | Notes |
|---|---|---|
| Forecast | `https://api.open-meteo.com/v1/forecast` | current + hourly + daily in one call |
| History | `https://archive-api.open-meteo.com/v1/archive` | reanalysis, 1940 → ~5 days ago |
| Air quality | `https://air-quality-api.open-meteo.com/v1/air-quality` | US + EU AQI, six pollutants, six pollens |
| Marine | `https://marine-api.open-meteo.com/v1/marine` | wave height/period/direction, sea temperature |
| Geocoding | `https://geocoding-api.open-meteo.com/v1/search` | returns `timezone`, `country_code`, `population` |

Verified on 2026-12-23 by real requests, not by reading the docs: every parameter name
below was sent to the live service and accepted, and the responses are committed under
`fixtures/captured/` with a manifest. What that bought us:

* the ten archive parameters (`rain_sum`, `snowfall_sum`, `precipitation_hours`,
  `wind_gusts_10m_max`, `wind_direction_10m_dominant`, `daylight_duration`, …) are
  confirmed present on the archive host, which is a different codebase from the forecast
  host and does not carry every forecast variable;
* `snowfall` is centimetres and `snow_depth` is metres — two different units in the same
  response;
* `precipitation_hours` is a float (17.0), not an integer;
* the archive's daily aggregates reconcile with its own hourly series (sum of hourly
  precipitation over 2026-12-01 = 7.80 mm = `precipitation_sum`), which is the invariant
  the parser relies on. It is asserted in the tests.

Archive-specific behaviour:

* **Data lags by roughly five days.** Ask for yesterday and you get an error, not a
  guess. `/v1/history` defaults to yesterday and surfaces the upstream message.
* Range is capped at 366 days per request and starts at 1940-01-01; both are enforced
  locally with a 422 rather than round-tripped.

Geocoding specifics worth knowing: results are ranked by population, so `Hyderabad`
returns Telangana (7.0 M) before Sindh (1.9 M) — §"Hyderabad problem" below — and the
second result preserves its diacritics (`Hyderābād`). Do not fold them; people search
with them.

Key parameters used: `latitude`, `longitude`, `timezone=auto`, `forecast_days`,
`current=…`, `hourly=…`, `daily=…`, `wind_speed_unit=kmh`, `temperature_unit=celsius`,
`precipitation_unit=mm`.

Quirks worth knowing:

* **`timezone=auto` returns local wall-clock strings with no offset.** You must attach
  the zone yourself or every timestamp silently becomes UTC.
* **`snowfall` is centimetres**, not millimetres, in both `current` and `hourly`.
* `visibility` is metres in the hourly block, while the API's temperature units are
  degrees — one of the few places a unit string does not travel with the number.
* `is_day` is an integer 0/1, not a boolean.
* Air-quality and marine are different hosts with different rate limits.

**Transport, when the server has no egress.** `/v1/plan/open_meteo` returns the exact
URLs the adapter would call, and `POST /v1/mirror` accepts the bodies back and parses them
through the same code. That exists because this project was built in a sandbox with no
route to `api.open-meteo.com` while the *browser* had one. It is not a mock and not a
separate parser: the same adapter, the same validation, the same merge. Deployed with
normal egress, neither endpoint is used.

Licence: CC BY 4.0 — attribution is required and is carried in `sources[].attribution`.
The free tier is for non-commercial use; Open-Meteo sells a commercial tier, and if you
are monetising this, buy it.

---

## MET Norway (yr.no) — **observed** · no key, but a required User-Agent

| Surface | URL |
|---|---|
| Forecast | `https://api.met.no/weatherapi/locationforecast/2.0/compact` |

`?lat=&lon=` with five decimals. Response is a GeoJSON `Feature` whose
`properties.timeseries[]` is hourly; each entry carries `data.instant.details` (SI
units!) plus `next_1_hours` and `next_6_hours` blocks with a `symbol_code`.

Quirks:

* **Everything is SI: wind in m/s, temperature in °C, pressure in hPa.** Wind is the
  trap — 4.2 m/s is 15.1 km/h.
* The forecast symbol lives in `next_1_hours.summary.symbol_code`, not on the instant
  block, so "current conditions" require borrowing the next hour's symbol.
* `symbol_code` includes a `_day` / `_night` / `_polartwilight` suffix that must be
  stripped before lookup.
* Terms require an identifying `User-Agent` with contact details; requests without one
  get 403. Ours is configurable via `WEATHERAPI_UA`/`WEATHERAPI_CONTACT`.

---

## weather.com / Weather Underground — **observed** · publishable key

Two brands, one host. `weather.com` and `wunderground.com` both call `api.weather.com`
directly with the same application key that ships in their JavaScript; there is no user
session involved.

| Surface | URL | Use |
|---|---|---|
| Current | `/v3/wx/observations/current?geocode=lat,lon` | station-blended observation |
| Hourly | `/v3/wx/forecast/hourly/2day` | 48 hours |
| Daily | `/v3/wx/forecast/daily/{3..15}day` | narrative + per-day numbers |
| Alerts | `/v3/alerts/headlines` | headlines for a point |
| PWS | `/v2/pws/observations/current?stationId=` | Weather Underground personal stations |

Common params: `geocode` (comma lat/lon, four decimals is enough), `format=json`,
`units=m|e|h|s`, `language=en-US`, `apiKey`.

Quirks:

* **Column-oriented arrays.** `temperatureMax[i]`, `iconCode[i]`, `validTimeLocal[i]`
  are parallel; an off-by-one in one array mislabels a whole week. Our adapter indexes
  once and reuses the index (`tests/test_providers.py::test_weather_com_columns_stay_aligned`).
* `units=m` gives °C / km/h / hPa / mm. `units=h` is the UK hybrid (°C, mph).
* `validTimeLocal` is `2024-05-01T07:00:00+0100` — a four-digit offset that Python's
  `fromisoformat` rejects before 3.11 unless you insert the colon.
* The PWS route is genuinely different data: a single rooftop station, not a blend. It
  is the only way to get "what is happening on my street".

The key is publishable, not secret — but it is *theirs*, and it is rate-limited per key.
Our cache TTLs (10 min current / 30 min hourly / 60 min daily) exist to stay well inside
courtesy limits.

---

## MSN Weather — **observed** · publishable key

| Surface | URL |
|---|---|
| Overview | `https://api.msn.com/weather/overview` |

`?apikey=<publishable>&ocid=msftweather&cm=en-us&it=web&scn=ANON&units=C&wrapodata=false&cuthour=true&latitude=&longitude=`

The Windows weather widget and the msn.com weather page share this endpoint. One call
returns current conditions, hourly, ~10 days, notices, and sun/moon data.

Shape, as observed across several independent clients:

```
{"value":[{"responses":[{"weather":[{"current":{…},"hourly":[…],"daily":[…],"sunMoon":{…}}]}]}]}
```

Quirks:

* **Deep, redundant wrapping.** `value[0].responses[0].weather[0]` is where the data
  starts; the adapter searches for it structurally rather than trusting the depth.
* Field names vary between surfaces (`cap` vs `condition`, `skyCode` vs `iconId`), so
  the parser is alias-driven — see `weatherapi/core/tolerant.py`.
* `units=C` is Celsius; there is a Fahrenheit mode but mixing them is how you ship a
  bug that only shows up in Florida.

---

## Met Office (DataPoint) — **observed** · publishable sample key

| Surface | URL |
|---|---|
| Site list | `https://datapoint.metoffice.gov.uk/public/data/val/wxfcs/all/json/sitelist` |
| Forecast | `…/wxfcs/all/json/{siteId}?res=3hourly` |
| Observations | `…/wxobs/all/json/{siteId}?res=hourly` |

Quirks — this API is a fossil and it shows:

* **Single-letter keys.** `T` temperature, `F` feels-like, `S` wind speed **in mph**,
  `G` gust, `D` direction, `H` humidity, `P` pressure, `V` visibility, `W` weather type,
  `U` UV, `Pp` precipitation probability, `R` precipitation, `$` minutes past midnight.
* **`S` and `G` are mph**, not km/h, despite the rest of the payload being metric. Our
  snapshot test pins 9 mph → 14.48 km/h.
* There is **no daily resource**. You fold the 3-hourly rows by local date yourself.
* Site resolution is a nearest-neighbour search over the site list (Haversine), cached
  for 30 days. The list is ~6 MB — do not fetch it per request.
* The modern `weather.metoffice.gov.uk` site uses a different, non-public API. We use
  the documented one deliberately.

---

## BBC Weather — **observed** · publishable locator key

| Surface | URL |
|---|---|
| Locator | `https://locator-service.api.bbci.co.uk/locations?api_key=…&s={query}` |
| Forecast | `https://weather-broker-cdn.api.bbci.co.uk/en/forecast/aggregated/{id}` |
| Observation | `https://weather-broker-cdn.api.bbci.co.uk/en/observation/{id}` |
| RSS fallback | `…/en/forecast/rss/3day/{id}` |

Quirks:

* The BBC needs **its own location id**; you cannot query by coordinates. The locator
  returns suggestions, and we pick the geographically closest one.
* The aggregated feed repeats each date twice (day and night). Folding by date is
  required or you get a 12-row "week".
* `weatherType` is the Met Office code range (0–30) — the two tables are identical for
  the overlapping range, and a test asserts it.
* Visibility is a **code**, not a distance: `UN VP P M MO G GO VG EX`. Publishing `GO`
  as "15 km" is our mapping, not the BBC's claim.
* Observation data is "nearest station", which can be 20 km away. That is why the
  response names the station.

---

## AccuWeather — **observed** endpoints, **inferred** payload

| Surface | URL |
|---|---|
| Autocomplete | `https://www.accuweather.com/web-api/autocomplete?query=&language=en-us&r={ms}` |
| Three-day redirect | `https://www.accuweather.com/web-api/three-day-redirect?key={locationKey}` |
| Licensed API (optional) | `https://dataservice.accuweather.com/…` with `ACCUWEATHER_API_KEY` |

`three-day-redirect` answers `302` and lands on the canonical forecast document
(`/en/gb/london/ec4a-2/weather-forecast/328328?type=locality`). The forecast then lives
in that page — historically inside a `div.template-root` today, and in an embedded JSON
state blob in most builds.

This is the one adapter with a genuinely unknown payload detail, so it is honest about
it:

1. If `ACCUWEATHER_API_KEY` is set, we use the **documented** API and never parse HTML.
2. Otherwise we fetch the page and look for state blobs by name
   (`__NEXT_DATA__`, `__INITIAL_DATA__`, `__INITIAL_STATE__`, …), then JSON-LD, then the
   largest inline JSON object containing a temperature.
3. If none of that yields a forecast, the adapter returns **no sections and a warning**
   rather than inventing numbers. `/v1/raw/accuweather` shows the failure.

Evidence for the web surface: the autocomplete + redirect chain is confirmed by
independent clients (`victrme/racle-meteo`, `goodnight000/api-anything` research notes),
which is also where the "the markup lives under `.template-root`" detail comes from.

---

## Timeanddate.com — **inferred** · HTML-derived, off by default

No JSON API exists. The adapter reads the sun page and extracts labelled times
("Sunrise" → nearest time token after the label). It is deliberately opt-in
(`WEATHERAPI_PROVIDERS=…,timeanddate`) and it is **not** the source of the astronomy we
serve: the local solver is, and timeanddate is published as a witness when the two
disagree.

Why bother at all? Because the honest way to ship astronomy is to compute it *and* to
say what an independent reference thinks — and because their terms do not permit
redistribution, which the catalogue records.

---

## Yahoo Weather — **degraded** · needs OAuth 1.0a

Yahoo's public Weather API (YQL) was shut down in January 2019. Its successor, the
`weather-ydn-yql.media.yahoo.com/forecastrss` endpoint, requires OAuth 1.0a client
credentials and has been unreliable for years; the current weather.yahoo.com front end
licenses its forecast data from a third party, so scraping it mostly re-derives numbers
we already have from a source that will answer us directly.

The adapter therefore reports itself **unavailable** unless `YAHOO_CLIENT_ID` and
`YAHOO_CLIENT_SECRET` are present, in which case it will attempt the signed RSS path.
`/v1/providers` shows exactly that, and `/v1/forecast` records `yahoo: …retired…` in
`consensus.providers_failed`.

---

## NWS / NOAA — **observed** · no key, US only

| Surface | URL |
|---|---|
| Discovery | `https://api.weather.gov/points/{lat},{lon}` |
| Hourly | the `forecastHourly` URL the discovery returns |
| Alerts | `https://api.weather.gov/alerts/active?point=lat,lon` |

The official upstream that US commercial resellers re-publish, which is why it carries
the highest merge weight for US points.

Quirks:

* **Two-step discovery.** You cannot guess the grid URL; you must follow
  `/points → forecastHourly`. The grid can change when NWS re-grids a region.
* Temperatures are Fahrenheit with `temperatureUnit: "F"` — honour the field, don't
  assume.
* `windSpeed` is a *string*: `"10 mph"`, `"5 to 10 mph"`, sometimes `"10 to 15 km/h"`.
  We parse the upper bound and honour the stated unit.
* There is no daily product in `forecastHourly`; daily rows are folded from hourly.
* Alerts are CAP with real polygons — the only genuine alert source in this catalogue.

---

## The "Hyderabad problem" — why a gazetteer needs help

`q=Hyderabad, Pakistan` is an ordinary thing to type and a reliably wrong thing to send
to a gazetteer unchanged: Open-Meteo's geocoder answers `Hyderabad` with Telangana's 7.0 M
city and never reaches the Sindh one 1,900 km away. The resolver therefore splits the
query, searches the bare name with a wider limit, and prefers a hit whose country, region
or country code matches the qualifier:

```
"Hyderabad, Pakistan"  -> name="Hyderabad", qualifier="pakistan" -> 25.397, 68.377 (Sindh)
"Hyderabad"            -> no qualifier                           -> 17.384, 78.456 (Telangana)
"London, United Kingdom" -> qualifier="united kingdom"           -> the right London
```

If nothing matches the qualifier the top-ranked result is used, so a bad qualifier
degrades to the unqualified answer instead of a 404.

# Cross-cutting normalisation

## Units, per publisher (the part that silently ruins weather apps)

| Publisher gives | Unit | Canonical |
|---|---|---|
| Open-Meteo wind | km/h | km/h ✅ |
| MET Norway wind | **m/s** | ×3.6 |
| Met Office wind (`S`,`G`) | **mph** | ×1.609344 |
| weather.com wind (`units=m`) | km/h | ✅ |
| BBC wind | km/h | ✅ |
| AccuWeather (licensed, `metric=true`) | km/h | ✅ |
| NWS wind | string, **mph** or km/h | parsed |
| Open-Meteo snowfall | **cm** | ×10 → mm |
| weather.com `snowQpf` | **inches** | ×25.4 → mm |
| Everything else precipitation | mm | ✅ |

Pressure: hPa everywhere except weather.com `units=e` and US surfaces (inHg).
Visibility: km except Open-Meteo hourly (m) and BBC/Met Office (codes).

## Condition codes

Five vocabularies → one enum. See `weatherapi/core/codes.py`; the tables are pinned in
`tests/test_codes.py`.

| Publisher | Vocabulary |
|---|---|
| Open-Meteo, MET Norway | WMO 4677 (0–99) |
| weather.com / WU | icon codes 1–48 |
| Met Office, BBC | significant weather 0–30 |
| AccuWeather | icon ids 1–44 |
| MSN | `skyCode` names and numeric ids |
| NWS | free text (`shortForecast`) |

Unknown codes never raise — they land on `unknown`, and the raw value is preserved in
`condition.raw` / `condition.raw_system` so a new code is a five-minute fix rather than a
mystery.

# What this project deliberately does not do

Reverse engineering has a line, and it is not a blurry one:

* **No authentication is bypassed.** Every endpoint here is reachable by an anonymous
  browser GET. The "keys" are publishable application identifiers that the vendors ship
  in their own client code, not user credentials.
* **No paywalls, no CAPTCHA solving, no fingerprint spoofing.** If a surface puts a
  challenge in front of us, the adapter reports a failure.
* **No credential harvesting.** Nothing in this repository reads cookies, tokens, or
  browser storage.
* **Rate limits are respected**: per-host concurrency caps, conditional GETs, generous
  TTLs, and a circuit breaker that backs off silently for 90 s.
* **Attribution travels with the data** in `sources[]`, and the catalogue records each
  licence, including the ones that forbid redistribution (timeanddate, AccuWeather web).
  Read them before you run this commercially; several of these sources expect you to
  license the official API instead, and for good reason.

# Verification checklist for a live machine

```bash
# 1. Does anything answer at all?
weatherapi providers

# 2. What does each one actually return?
weatherapi probe --query London --record

# 3. Where is the raw payload for the fragile ones?
curl -s 'localhost:8080/v1/raw/accuweather?q=London' | jq .payload.sections
curl -s 'localhost:8080/v1/raw/msn?q=London'         | jq .payload.current

# 4. Do the sources agree, and where don't they?
curl -s 'localhost:8080/v1/aggregate?q=London' | jq '.consensus'

# 5. Is the astronomy still within a minute of the almanac?
python -m weatherapi astro --lat 51.5074 --lon -0.1278 --tz Europe/London --date 2024-06-21
```
