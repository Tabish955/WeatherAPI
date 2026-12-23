# Fixtures

Two kinds of file live here and they are not interchangeable:

* **`captured/`** — real responses from Open-Meteo, stored verbatim, with a manifest
  recording the exact URLs. These are evidence. `tests/test_open_meteo_live.py` asserts
  the numbers they contain.
* **`<provider>/`** — generated, shape-accurate payloads for the other nine adapters,
  produced by `weatherapi/fixtures_builder.py`. These are scaffolding for adapters whose
  hosts this project could not reach, and they say so.

The rest of this file is about the second kind.

## What these are

**Generated, not scraped.** The field names, nesting, units and quirks were copied from
each real service (see `docs/ENDPOINTS.md` for the evidence behind every claim); the
*values* are synthetic London weather. They are internally consistent, and they are
deliberately not identical across providers — the disagreements are what exercise the
consensus maths in the tests and in `serve --demo`.

```
open_meteo/   forecast.json  air.json  geocode.json
met_no/       forecast.json
weather_com/  current.json  hourly.json  daily.json  alerts.json  pws.json
bbc/          aggregated.json  observation.json  locator.json
metoffice/    forecast.json  sitelist.json  observation.json
msn/          overview.json
nws/          points.json  hourly.json  alerts.json
accuweather/  autocomplete.json  three_day.html
timeanddate/  sun.html
GENERATED_AT  timestamp of the last build
```

## Why they expire

Every adapter filters "from now onwards", so a fixture set older than a day produces an
empty hourly list. Two things handle that:

* `weatherapi/fixtures_builder.py` regenerates them automatically when they are more
  than six hours old (`ensure_fresh`), which the test session calls before it runs.
* You can always rebuild by hand:

```bash
python -m weatherapi.fixtures_builder     # or: python tools/make_fixtures.py
```

## Prefer real captures

When you have network access, record the real thing:

```bash
weatherapi probe --record --query London
```

That writes normalised payloads to `fixtures/live/<provider>/payload.json` — the actual
shape each adapter saw, which is what you want in front of you when an upstream changes
a field and a test goes red.
