# Using this API from a website

Everything below assumes `API` is your deployment origin, e.g.
`https://weatherapi-gray.vercel.app`. No keys, no auth, no SDK.

## CORS

`Access-Control-Allow-Origin: *` on every response, and preflight (`OPTIONS`) succeeds for
`GET` and `POST`. Any origin can call it, including `file://` during development. Nothing
here is user-specific, so there is no origin allowlist to maintain and no cookie to leak.

```bash
# what a browser asks before a cross-origin POST
curl -i -X OPTIONS "$API/v1/mirror" \
  -H 'Origin: https://my-site.example' \
  -H 'Access-Control-Request-Method: POST'
# access-control-allow-origin: *
# access-control-allow-methods: GET, POST, OPTIONS
```

## The calls a weather site actually needs

| Need | Call | Typical latency |
|---|---|---|
| Hero card, current conditions | `GET /v1/current?q=Hyderabad, Pakistan` | ~250 ms |
| 24-hour strip | `GET /v1/hourly?q=…&hours=24` | ~300 ms |
| 7-day forecast | `GET /v1/daily?q=…&days=7` | ~300 ms |
| Whole page in one request | `GET /v1/forecast?q=…&days=7&hours=24` | ~400 ms |
| Sun & moon only | `GET /v1/astro?q=…&days=7` | **~0 ms** (computed, no network) |
| Air quality | `GET /v1/air?q=…` | ~300 ms |
| Any past day | `GET /v1/history?q=…&start=2026-12-01&end=2026-12-02` | ~400 ms |

Coordinates are cheaper and more accurate than a name: `?lat=25.396&lon=68.378&tz=Asia/Karachi`.

**Ask for only what the page renders.** `sections=` skips upstream work, not just output:
`/v1/forecast?q=…&sections=current,daily` will not fetch the hourly block or air quality.

## Units

`units=metric` (°C, km/h, hPa, mm, km) · `imperial` (°F, mph, inHg, in, mi) ·
`uk` (°C with mph) · `scientific` (m/s). The response always echoes the unit labels in
`units`, so never hard-code them:

```js
const { temperature, wind_speed } = data.units;   // "°C", "km/h"
```

## Copy-paste client

```js
const API = 'https://weatherapi-gray.vercel.app';

export async function weather(place, { units = 'metric', days = 7, hours = 24 } = {}) {
  const q = new URLSearchParams({ units, days, hours, sections: 'current,hourly,daily,astro,air' });
  if (typeof place === 'string') q.set('q', place);
  else { q.set('lat', place.lat); q.set('lon', place.lon); }

  const res = await fetch(`${API}/v1/forecast?${q}`);
  if (!res.ok) {
    const problem = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(problem.detail || `Weather API ${res.status}`);
  }
  return res.json();
}

// Render something sane:
const data = await weather('Hyderabad, Pakistan');
document.querySelector('#now').textContent =
  `${Math.round(data.current.temperature)}${data.units.temperature}`;
document.querySelector('#cond').textContent = data.current.condition.label;
document.querySelector('#sun').textContent =
  `${data.astro[0].sun.sunrise.slice(11, 16)} → ${data.astro[0].sun.sunset.slice(11, 16)}`;
```

### With the visitor's location

```js
navigator.geolocation.getCurrentPosition(async ({ coords }) => {
  const data = await weather({ lat: coords.latitude, lon: coords.longitude });
  render(data);
}, () => weather('Hyderabad, Pakistan').then(render), { timeout: 6000 });
```

Ask the server for a name rather than reverse-geocoding yourself — pass bare coordinates
and `location.label` comes back filled in.

## Embedding the widget

If you want a card without writing any of the above:

```html
<script src="https://weatherapi-gray.vercel.app/widget.js"
        data-city="Hyderabad, Pakistan"
        data-units="metric"
        data-days="3"
        data-theme="dark"></script>
```

It renders into a shadow root (so it cannot collide with your CSS), uses the visitor's
geolocation when `data-city` is omitted, and refreshes every 10 minutes. Other attributes:
`data-target="#slot"` to render in place, `data-api` if the script is self-hosted, and
`data-lat` / `data-lon`.

## Caching

The edge sends `Cache-Control: public, max-age=0, s-maxage=60,
stale-while-revalidate=240` for `/v1/*`, so a burst of visitors hits upstream once.
Upstream responses are themselves cached server-side (10 min current, 30 min hourly,
60 min daily), which is also what keeps you inside Open-Meteo's fair-use limits.

In the browser, cache for a few minutes yourself rather than polling on scroll:

```js
const key = `wx:${place}:${units}`;
const cached = JSON.parse(sessionStorage.getItem(key) || 'null');
if (cached && Date.now() - cached.at < 5 * 60_000) return cached.data;
// …else fetch, then sessionStorage.setItem(key, JSON.stringify({ at: Date.now(), data }))
```

## Errors

| Status | Meaning | What to do |
|---|---|---|
| `400` | bad `units`, `sections` or `providers` | your bug — fix the query |
| `404` | unknown provider or path | your bug |
| `422` | place not resolved, or a bad date range | show "check the place name" |
| `502` | upstream refused or returned junk | retry once, then show a cached value |

Errors are always `{"detail": "human readable reason"}`. Every successful response also
carries `warnings: []` — surface those in a console, not the UI.

## Attribution

Open-Meteo data is CC BY 4.0: keep the credit line (the widget renders one) and link to
<https://open-meteo.com/>. The API already returns the required string in
`sources[].attribution` if you would rather render it yourself.

## Stability

The response shape is versioned in `meta.version`; `sources[]`, `consensus` and
`meta` are additive. Field names carry their canonical unit (`temp_c`, `wind_kph`) inside
the engine, but **the JSON you receive is already converted** — `current.temperature` is
in whatever `units` you asked for. If you need the raw upstream payload for one publisher
while debugging, `GET /v1/raw/open_meteo?q=…` returns it.
