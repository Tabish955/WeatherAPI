/*!
 * WeatherAPI widget — a drop-in current-conditions card.
 *
 *   <script src="https://your-api.vercel.app/widget.js"
 *           data-city="Hyderabad, Pakistan"
 *           data-units="metric"></script>
 *
 * Optional attributes:
 *   data-city    place name (default: browser geolocation, then "London")
 *   data-lat/lon coordinates, if you already know them
 *   data-units   metric | imperial | uk   (default metric)
 *   data-days    how many forecast days to show, 0-7 (default 3)
 *   data-api     API origin, if it is not the script's own origin
 *   data-target  element selector to render into (default: appends to <body>)
 *   data-theme   dark | light (default dark)
 *
 * No dependencies, no build step, ~4 KB. Renders into a shadow root so it cannot
 * collide with your stylesheet, and refreshes every 10 minutes.
 */
(function () {
  'use strict';

  var script = document.currentScript || (function () {
    var all = document.getElementsByTagName('script');
    return all[all.length - 1];
  })();

  var apiBase = (script.getAttribute('data-api') ||
    (script.src ? new URL(script.src, location.href).origin : location.origin)).replace(/\/$/, '');
  var units = script.getAttribute('data-units') || 'metric';
  var days = Math.max(0, Math.min(7, parseInt(script.getAttribute('data-days') || '3', 10)));
  var theme = script.getAttribute('data-theme') || 'dark';
  var city = script.getAttribute('data-city') || '';
  var lat = script.getAttribute('data-lat');
  var lon = script.getAttribute('data-lon');

  var host = script.getAttribute('data-target')
    ? document.querySelector(script.getAttribute('data-target'))
    : null;
  if (!host) {
    host = document.createElement('div');
    host.style.cssText = 'position:fixed;right:18px;bottom:18px;z-index:2147483000;max-width:320px';
    (document.body || document.documentElement).appendChild(host);
  } else {
    host.style.cssText += ';display:block;max-width:360px';
  }

  var root = host.attachShadow ? host.attachShadow({ mode: 'open' }) : host;

  function el(tag, css, text) {
    var node = document.createElement(tag);
    if (css) node.style.cssText = css;
    if (text != null) node.textContent = text;
    return node;
  }

  function place(params) {
    if (lat && lon) { params.set('lat', lat); params.set('lon', lon); if (city) params.set('name', city); }
    else if (city) params.set('q', city);
  }

  function query(extra) {
    var params = new URLSearchParams();
    place(params);
    params.set('units', units);
    params.set('sections', days > 0 ? 'current,daily' : 'current');
    params.set('days', String(Math.max(1, days)));
    params.set('hours', '1');
    Object.keys(extra || {}).forEach(function (key) { params.set(key, extra[key]); });
    return params.toString();
  }

  function draw(data) {
    var palette = theme === 'light'
      ? { bg: '#ffffff', ink: '#10182b', dim: '#5a677e', line: 'rgba(16,24,43,.10)' }
      : { bg: 'rgba(14,19,31,.94)', ink: '#eef2fa', dim: '#94a3b4', line: 'rgba(255,255,255,.12)' };

    root.innerHTML = '';
    var style = el('style', '');
    style.textContent = [
      ':host, .wx{all:initial}',
      '.wx{display:block;font:13px/1.45 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;',
      '  background:' + palette.bg + ';color:' + palette.ink + ';border:1px solid ' + palette.line + ';',
      '  border-radius:16px;padding:14px 16px;box-shadow:0 12px 34px rgba(4,8,16,.28);',
      '  backdrop-filter:blur(12px);max-width:100%}',
      '.row{display:flex;align-items:baseline;justify-content:space-between;gap:10px}',
      '.now{font-size:34px;font-weight:650;letter-spacing:-.02em}',
      '.cond{font-size:13px;color:' + palette.dim + '}',
      '.place{font-size:11.5px;text-transform:uppercase;letter-spacing:.09em;color:' + palette.dim + '}',
      '.meta{font-size:11.5px;color:' + palette.dim + ';margin-top:6px}',
      '.days{display:flex;gap:8px;margin-top:11px;padding-top:11px;border-top:1px solid ' + palette.line + '}',
      '.day{flex:1;text-align:center}',
      '.day b{display:block;font-size:12.5px;font-weight:600}',
      '.day span{display:block;font-size:11px;color:' + palette.dim + '}',
      '.foot{margin-top:9px;font-size:10px;color:' + palette.dim + ';letter-spacing:.02em}',
      '.foot a{color:inherit}'
    ].join('\n');
    root.appendChild(style);

    var card = el('div', '');
    card.className = 'wx';
    var c = data.current || {};
    var unit = (data.units && data.units.temperature) || '°C';

    var head = el('div', '');
    head.className = 'row';
    var left = el('div', '');
    left.appendChild(el('div', 'font-size:11.5px;color:' + palette.dim, data.location && data.location.label));
    left.appendChild(el('div', 'font-size:34px;font-weight:650', Math.round(c.temperature) + unit));
    var right = el('div', 'text-align:right');
    right.appendChild(el('div', 'font-size:13px', (c.condition && c.condition.label) || '—'));
    if (c.wind) {
      right.appendChild(el('div', 'font-size:11.5px;color:' + palette.dim,
        Math.round(c.wind.speed) + ' ' + ((data.units && data.units.wind_speed) || 'km/h') +
        (c.wind.compass ? ' ' + c.wind.compass : '')));
    }
    head.appendChild(left);
    head.appendChild(right);
    card.appendChild(head);

    if (typeof c.feels_like === 'number') {
      card.appendChild(el('div', '', 'Feels like ' + Math.round(c.feels_like) + unit +
        (c.humidity != null ? ' · ' + Math.round(c.humidity) + '% humidity' : '')));
    }

    var list = (data.daily || []).slice(0, days);
    if (list.length) {
      var strip = el('div', '');
      strip.className = 'days';
      list.forEach(function (day) {
        var box = el('div', '');
        box.className = 'day';
        var label = new Date(day.date + 'T12:00:00').toLocaleDateString(undefined, { weekday: 'short' });
        box.appendChild(el('b', '', label));
        box.appendChild(el('span', '', Math.round(day.temperature.max) + '°'));
        box.appendChild(el('span', '', Math.round(day.temperature.min) + '°'));
        if (day.sun && day.sun.sunrise) {
          box.appendChild(el('span', '', new Date(day.sun.sunrise).toLocaleTimeString(undefined,
            { hour: '2-digit', minute: '2-digit', hour12: false }) + '↑'));
        }
        strip.appendChild(box);
      });
      card.appendChild(strip);
    }

    var foot = el('div', '');
    foot.className = 'foot';
    foot.innerHTML = 'Weather by <a href="' + apiBase + '/docs" target="_blank" rel="noopener">WeatherAPI</a>' +
      ' · Open-Meteo (CC BY 4.0)';
    card.appendChild(foot);

    root.appendChild(card);
  }

  function fail(message) {
    root.innerHTML = '';
    var box = el('div', 'font:12px/1.5 system-ui,sans-serif;padding:10px 12px;border-radius:12px;' +
      'background:rgba(255,107,129,.12);color:#ff6b81;border:1px solid rgba(255,107,129,.3)', message);
    root.appendChild(box);
  }

  function load() {
    var params = query();
    fetch(apiBase + '/v1/forecast?' + params, { mode: 'cors' })
      .then(function (res) {
        if (!res.ok) throw new Error('API returned ' + res.status);
        return res.json();
      })
      .then(draw)
      .catch(function (err) { fail('Weather unavailable: ' + err.message); });
  }

  // No city and no coordinates: ask the browser, then fall back to a default.
  if (!city && !(lat && lon) && navigator.geolocation) {
    navigator.geolocation.getCurrentPosition(
      function (pos) {
        lat = pos.coords.latitude.toFixed(3);
        lon = pos.coords.longitude.toFixed(3);
        load();
      },
      function () { city = 'London'; load(); },
      { timeout: 6000, maximumAge: 600000 }
    );
  } else {
    if (!city && !(lat && lon)) city = 'London';
    load();
  }

  setInterval(load, 600000);
})();
