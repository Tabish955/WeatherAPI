"""Fixture builder.

The repository ships *shape-accurate* sample payloads for every adapter so the whole
engine can be exercised, and the dashboard demonstrated, without a single outbound
request. They are generated, not scraped: the field names, nesting and units were
copied from the real services (see docs/ENDPOINTS.md for the evidence behind each),
but the numbers are synthetic London weather that is internally consistent and
deliberately not identical across providers -- so the consensus maths has something
real to chew on.

Timestamps are anchored to the moment of generation, because every adapter filters
"from now onwards". A fixture set older than a day therefore looks empty; the engine
regenerates them automatically in offline mode (``ensure_fresh``) and you can always
run ``python tools/make_fixtures.py`` yourself.

When you have network access, prefer real captures: ``weatherapi probe --record``
writes normalised payloads to ``fixtures/live/<provider>/``.
"""

from __future__ import annotations

import json
import math
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from .core.config import FIXTURE_DIR

LONDON = {"lat": 51.5074, "lon": -0.1278, "tz": "Europe/London", "name": "London"}
NYC = {"lat": 40.7128, "lon": -74.0060, "tz": "America/New_York", "name": "New York"}


def _rng(seed: int = 7) -> random.Random:
    return random.Random(seed)


def _series(anchor: datetime, tz: ZoneInfo, count: int, step_hours: int = 1):
    """A smooth diurnal temperature curve plus a little noise."""
    start = anchor.astimezone(tz).replace(minute=0, second=0, microsecond=0)
    for i in range(count):
        when = start + timedelta(hours=i * step_hours)
        hour_angle = (when.hour - 4) / 24 * 2 * math.pi
        base = 11.5 + 4.6 * math.sin(hour_angle)
        yield i, when, base


def _iso(when: datetime, *, zulu: bool = False) -> str:
    if zulu:
        return when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return when.strftime("%Y-%m-%dT%H:%M")


# --- Open-Meteo ---------------------------------------------------------------
def open_meteo(anchor: datetime) -> dict[str, str]:
    tz = ZoneInfo(LONDON["tz"])
    rng = _rng(11)
    hours, temps, feels, humidity, dew, precip, pop, code, wind, gust, wdir, cloud, uv, vis = (
        [], [], [], [], [], [], [], [], [], [], [], [], [], [])
    for i, when, base in _series(anchor, tz, 96):
        temp = round(base + rng.uniform(-0.4, 0.4), 1)
        wet = 61 <= (when.hour % 24) <= 63 or 80 <= (when.hour % 24) <= 81
        hours.append(when.strftime("%Y-%m-%dT%H:%M"))
        temps.append(temp)
        feels.append(round(temp - 0.8 + rng.uniform(-0.2, 0.2), 1))
        humidity.append(round(74 + rng.uniform(-6, 8)))
        dew.append(round(temp - 3.2, 1))
        precip.append(round(rng.uniform(0.1, 1.4), 2) if wet else 0.0)
        pop.append(85 if wet else rng.choice([5, 10, 15, 20]))
        code.append(61 if wet else rng.choice([1, 2, 3, 3, 2]))
        wind.append(round(12 + rng.uniform(-4, 6), 1))
        gust.append(round(22 + rng.uniform(-5, 8), 1))
        wdir.append(rng.choice([200, 210, 220, 230, 240]))
        cloud.append(rng.choice([45, 62, 78, 90, 100]))
        uv.append(round(max(0.0, 3.4 * math.sin((when.hour - 6) / 12 * math.pi)), 1)
                  if 6 <= when.hour <= 18 else 0.0)
        vis.append(18000 if not wet else 9500)

    days, dmax, dmin, dcode, dprecip, dpop, dgust, duv, dsunrise, dsunset = (
        [], [], [], [], [], [], [], [], [], [])
    for i in range(10):
        day = (anchor.astimezone(tz) + timedelta(days=i)).date()
        days.append(day.isoformat())
        dmax.append(round(16.2 + rng.uniform(-1.6, 1.6), 1))
        dmin.append(round(7.8 + rng.uniform(-1.2, 1.2), 1))
        dcode.append(rng.choice([2, 3, 61, 80, 1]))
        dprecip.append(round(rng.uniform(0, 4.2), 2))
        dpop.append(rng.choice([10, 25, 55, 80]))
        dgust.append(round(38 + rng.uniform(-6, 10), 1))
        duv.append(round(rng.uniform(1.5, 5.5), 1))
        # Rough but plausible solstice-season times; the engine solves these properly.
        dsunrise.append(f"{day.isoformat()}T0{6 if i % 2 else 7}:0{i % 6}:00")
        dsunset.append(f"{day.isoformat()}T2{0 if i % 2 else 1}:1{i % 6}:00")

    forecast = {
        "latitude": LONDON["lat"], "longitude": LONDON["lon"], "generationtime_ms": 0.41,
        "utc_offset_seconds": 3600, "timezone": LONDON["tz"], "timezone_abbreviation": "BST",
        "elevation": 14.0,
        "current_units": {"temperature_2m": "°C", "wind_speed_10m": "km/h"},
        "current": {
            "time": _iso(anchor, zulu=False), "interval": 900,
            "temperature_2m": 11.4, "relative_humidity_2m": 76,
            "apparent_temperature": 10.2, "is_day": 1, "precipitation": 0.0,
            "rain": 0.0, "showers": 0.0, "snowfall": 0.0, "weather_code": 3,
            "cloud_cover": 88, "pressure_msl": 1013.4, "wind_speed_10m": 14.8,
            "wind_direction_10m": 232, "wind_gusts_10m": 26.4,
        },
        "hourly_units": {"temperature_2m": "°C", "wind_speed_10m": "km/h"},
        "hourly": {
            "time": hours, "temperature_2m": temps, "relative_humidity_2m": humidity,
            "dew_point_2m": dew, "apparent_temperature": feels,
            "precipitation_probability": pop, "precipitation": precip,
            "rain": precip, "showers": [0.0] * len(hours), "snowfall": [0.0] * len(hours),
            "snow_depth": [0.0] * len(hours), "weather_code": code,
            "pressure_msl": [round(1013 + rng.uniform(-2, 2), 1) for _ in hours],
            "cloud_cover": cloud, "visibility": vis, "wind_speed_10m": wind,
            "wind_direction_10m": wdir, "wind_gusts_10m": gust, "uv_index": uv,
            "is_day": [1 if 6 <= int(h[11:13]) <= 19 else 0 for h in hours],
        },
        "daily_units": {"temperature_2m_max": "°C"},
        "daily": {
            "time": days, "weather_code": dcode, "temperature_2m_max": dmax,
            "temperature_2m_min": dmin,
            "apparent_temperature_max": [round(v - 1.1, 1) for v in dmax],
            "apparent_temperature_min": [round(v - 1.1, 1) for v in dmin],
            "sunrise": dsunrise, "sunset": dsunset,
            "daylight_duration": [14 * 3600 + 1800] * len(days),
            "uv_index_max": duv,
            "precipitation_sum": dprecip, "rain_sum": dprecip,
            "showers_sum": [0.0] * len(days),
            "snowfall_sum": [0.0] * len(days),
            "precipitation_hours": [round(p, 1) for p in dprecip],
            "precipitation_probability_max": dpop,
            "wind_speed_10m_max": [round(g * 0.7, 1) for g in dgust],
            "wind_gusts_10m_max": dgust,
            "wind_direction_10m_dominant": [225] * len(days),
        },
    }

    air = {
        "latitude": LONDON["lat"], "longitude": LONDON["lon"], "timezone": LONDON["tz"],
        "current_units": {"us_aqi": "USAQI"},
        "current": {
            "time": _iso(anchor), "european_aqi": 28.0, "us_aqi": 34.0, "pm10": 12.4,
            "pm2_5": 7.8, "carbon_monoxide": 210.0, "nitrogen_dioxide": 18.2,
            "sulphur_dioxide": 3.1, "ozone": 62.0, "alder_pollen": 0.0, "birch_pollen": 4.2,
            "grass_pollen": 11.6, "mugwort_pollen": 0.0, "olive_pollen": 0.0,
            "ragweed_pollen": 0.0,
        },
    }

    geocode = {
        "results": [
            {"id": 2643743, "name": "London", "latitude": 51.50853, "longitude": -0.12574,
             "elevation": 25.0, "feature_code": "PPLC", "country_code": "GB",
             "admin1_id": 6269131, "timezone": "Europe/London", "population": 8961989,
             "country_id": 2635167, "country": "United Kingdom", "admin1": "England"},
            {"id": 4119617, "name": "London", "latitude": 37.12898, "longitude": -84.08326,
             "elevation": 378.0, "feature_code": "PPLA2", "country_code": "US",
             "timezone": "America/New_York", "population": 8000,
             "country_id": 6252001, "country": "United States", "admin1": "Kentucky"},
        ],
        "generationtime_ms": 0.8,
    }

    return {
        "open_meteo/forecast.json": json.dumps(forecast, indent=2),
        "open_meteo/air.json": json.dumps(air, indent=2),
        "open_meteo/geocode.json": json.dumps(geocode, indent=2),
    }


# --- MET Norway ---------------------------------------------------------------
def met_no(anchor: datetime) -> dict[str, str]:
    rng = _rng(23)
    series = []
    start = anchor.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
    symbols = ["partlycloudy_day", "cloudy", "rain", "lightrain", "clearsky_day",
               "partlycloudy_night", "cloudy"]
    for i in range(72):
        when = start + timedelta(hours=i)
        temp = round(11.8 + 4.2 * math.sin((when.hour - 4) / 24 * 2 * math.pi)
                     + rng.uniform(-0.3, 0.3), 1)
        symbol = symbols[i % len(symbols)]
        series.append({
            "time": when.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "data": {
                "instant": {"details": {
                    "air_pressure_at_sea_level": round(1013.6 + rng.uniform(-1.5, 1.5), 1),
                    "air_temperature": temp,
                    "cloud_area_fraction": float(rng.choice([38, 62, 88, 100])),
                    "relative_humidity": round(75 + rng.uniform(-5, 6), 1),
                    "wind_from_direction": 230.0,
                    "wind_speed": round(4.2 + rng.uniform(-0.6, 1.2), 1),
                    "wind_speed_of_gust": round(7.4 + rng.uniform(-0.8, 1.6), 1),
                    "dew_point_temperature": round(temp - 3.1, 1),
                }},
                "next_1_hours": {
                    "summary": {"symbol_code": symbol},
                    "details": {"precipitation_amount": round(rng.choice([0, 0, 0, 0.4, 1.1]), 1)},
                },
                "next_6_hours": {
                    "summary": {"symbol_code": symbol},
                    "details": {"precipitation_amount": round(rng.uniform(0, 2.4), 1),
                                "probability_of_precipitation": float(rng.choice([20, 45, 70]))},
                },
            },
        })
    payload = {
        "type": "Feature",
        "geometry": {"type": "Point", "coordinates": [LONDON["lon"], LONDON["lat"], 14]},
        "properties": {
            "meta": {"updated_at": _iso(anchor, zulu=True),
                     "units": {"air_temperature": "celsius", "wind_speed": "m/s"}},
            "timeseries": series,
        },
    }
    return {"met_no/forecast.json": json.dumps(payload, indent=2)}


# --- weather.com / Weather Underground ---------------------------------------
def weather_com(anchor: datetime) -> dict[str, str]:
    tz = ZoneInfo(LONDON["tz"])
    rng = _rng(31)
    current = {
        "temperature": 11, "temperatureFeelsLike": 10, "dewPoint": 8,
        "humidity": 78, "pressureMeanSeaLevel": 1013.2, "pressureTendencyTrend": "Falling",
        "windSpeed": 15, "windGust": 26, "windDirection": 230, "cloudCover": 88,
        "visibility": 16.1, "uvIndex": 2, "precip1Hour": 0.0, "precipRate": 0.0,
        "wxPhraseLong": "Cloudy", "iconCode": 7, "dayOrNight": "D",
        "observationTimeUtc": _iso(anchor, zulu=True).replace("Z", "+0000"),
        "observationTimeLocal": anchor.astimezone(tz).strftime("%Y-%m-%dT%H:%M:%S%z"),
        "validTimeLocal": anchor.astimezone(tz).strftime("%Y-%m-%dT%H:%M:%S%z"),
    }

    times, temps, feels, humidity, wind, gust, wdir, cloud, uv, qpf, pop, icons, phrases \
        = ([] for _ in range(13))
    for i, when, base in _series(anchor, tz, 48):
        times.append(when.strftime("%Y-%m-%dT%H:%M:%S%z"))
        temps.append(round(base + rng.uniform(-0.5, 0.5)))
        feels.append(round(base - 1 + rng.uniform(-0.3, 0.3)))
        humidity.append(round(72 + rng.uniform(-8, 8)))
        wind.append(round(13 + rng.uniform(-4, 5)))
        gust.append(round(24 + rng.uniform(-4, 6)))
        wdir.append(rng.choice([220, 230, 240]))
        cloud.append(rng.choice([45, 70, 88, 100]))
        uv.append(round(max(0, 3.2 * math.sin((when.hour - 6) / 12 * math.pi)), 1)
                  if 6 <= when.hour <= 18 else 0)
        qpf.append(round(rng.choice([0, 0, 0, 0.5, 1.2]), 1))
        pop.append(rng.choice([5, 15, 40, 75]))
        icons.append(rng.choice([3, 6, 11, 26]))
        phrases.append(rng.choice(["Partly Cloudy", "Cloudy", "Light Rain", "Mostly Cloudy"]))

    hourly = {
        "validTimeLocal": times, "validTimeUtc": [0],
        "temperature": temps, "temperatureFeelsLike": feels, "relativeHumidity": humidity,
        "windSpeed": wind, "windGust": gust, "windDirection": wdir, "cloudCover": cloud,
        "uvIndex": uv, "qpf": qpf, "precipChance": pop, "iconCode": icons,
        "wxPhraseLong": phrases, "visibility": [16] * len(times),
        "pressureMeanSeaLevel": [1013] * len(times), "thunderIndex": [0] * len(times),
    }

    d_times, dmax, dmin, dicons, dtext, dqpf, dpop, dwind, dwgust, dwdir, dhum, duv, \
        dsunrise, dsunset = ([] for _ in range(14))
    for i in range(10):
        day = anchor.astimezone(tz) + timedelta(days=i)
        d_times.append(day.strftime("%Y-%m-%dT07:00:00%z"))
        dmax.append(round(15.6 + rng.uniform(-1.5, 1.5)))
        dmin.append(round(8.2 + rng.uniform(-1, 1)))
        dicons.append(rng.choice([3, 6, 11, 12, 26]))
        dtext.append(rng.choice(["Partly cloudy. High 16C. Winds SW at 15 to 25 km/h.",
                                 "Cloudy with periods of light rain. High 14C.",
                                 "Overcast. High 17C."]))
        dqpf.append(round(rng.uniform(0, 3.6), 1))
        dpop.append(rng.choice([10, 30, 60, 80]))
        dwind.append(round(15 + rng.uniform(-4, 6)))
        dwgust.append(round(28 + rng.uniform(-5, 8)))
        dwdir.append(225)
        dhum.append(round(72 + rng.uniform(-6, 6)))
        duv.append(round(rng.uniform(1.5, 5.0), 1))
        dsunrise.append(day.strftime("%Y-%m-%dT06:12:00%z"))
        dsunset.append(day.strftime("%Y-%m-%dT20:48:00%z"))

    daily = {
        "validTimeLocal": d_times, "temperatureMax": dmax, "temperatureMin": dmin,
        "iconCode": dicons, "narrative": dtext, "qpf": dqpf, "snowQpf": [0.0] * len(d_times),
        "precipChance": dpop, "windSpeed": dwind, "windGust": dwgust,
        "windDirection": dwdir, "relativeHumidity": dhum, "uvIndex": duv,
        "sunriseTimeLocal": dsunrise, "sunsetTimeLocal": dsunset,
        "calendarDayTemperatureMax": dmax, "calendarDayTemperatureMin": dmin,
        "dayOfWeek": ["Monday"] * len(d_times),
    }

    alerts = [{
        "detailKey": "UK-rain-001", "eventDescription": "Yellow rain warning",
        "severityCode": "MODERATE", "areaName": "London & South East England",
        "onsetTimeLocal": (anchor.astimezone(tz) + timedelta(hours=6)).isoformat(),
        "expireTimeLocal": (anchor.astimezone(tz) + timedelta(hours=18)).isoformat(),
        "issueTimeLocal": anchor.astimezone(tz).isoformat(),
        "headlineText": "Heavy rain may lead to some travel disruption.",
    }]

    pws = {"observations": [{
        "stationID": "ILONDON123", "obsTimeUtc": _iso(anchor, zulu=True),
        "humidity": 80, "winddir": 235, "uv": 1,
        "metric": {"temp": 11.2, "heatIndex": 11.2, "dewpt": 8.0, "windChill": 10.1,
                   "pressure": 1013.1, "precipRate": 0.0, "precipTotal": 0.4,
                   "windSpeed": 14.0, "windGust": 25.0},
    }]}

    return {
        "weather_com/current.json": json.dumps(current, indent=2),
        "weather_com/hourly.json": json.dumps(hourly, indent=2),
        "weather_com/daily.json": json.dumps(daily, indent=2),
        "weather_com/alerts.json": json.dumps(alerts, indent=2),
        "weather_com/pws.json": json.dumps(pws, indent=2),
    }


# --- BBC ----------------------------------------------------------------------
def bbc(anchor: datetime) -> dict[str, str]:
    tz = ZoneInfo(LONDON["tz"])
    rng = _rng(43)
    forecasts = []
    for i in range(6):
        day = anchor.astimezone(tz) + timedelta(days=i)
        reports = []
        for is_night, period_hour in ((False, 7), (True, 21)):
            tint = 0.9 if is_night else 0.0
            reports.append({
                "localDate": day.date().isoformat(),
                "localDateISO": day.date().isoformat(),
                "period": {"start": f"{day.date().isoformat()}T{period_hour:02d}:00:00Z",
                           "end": f"{day.date().isoformat()}T{period_hour + 12:02d}:00:00Z"},
                "isNight": is_night,
                "weatherType": rng.choice([3, 6, 7, 9, 11, 12]),
                "enhancedWeatherDescription": rng.choice(
                    ["Light rain", "Cloudy", "Sunny intervals", "Heavy rain"]),
                "gustSpeedKph": round(28 + rng.uniform(-6, 8) + tint),
                "windSpeedKph": round(16 + rng.uniform(-4, 5) + tint),
                "windDirection": "SW",
                "windDirectionFull": "South Westerly",
                "humidity": round(74 + rng.uniform(-6, 8)),
                "pressure": round(1013 + rng.uniform(-2, 2)),
                "visibility": rng.choice(["GO", "VG", "MO", "GO"]),
                "uvIndex": 0 if is_night else round(rng.uniform(1.5, 4.6), 1),
                "temperature": {"max": round(15.4 + rng.uniform(-1.5, 1.5)),
                                "min": round(8.4 + rng.uniform(-1, 1))},
                "precipitation": {"total": round(rng.uniform(0, 2.8), 1),
                                  "probability": rng.choice([10, 35, 60, 85])},
                "timeslots": [
                    {
                        "slot": f"{day.date().isoformat()}T{period_hour + h:02d}:00:00Z",
                        "startTime": f"{day.date().isoformat()}T{period_hour + h:02d}:00:00Z",
                        "temperature": round(13.2 + 2.4 * math.sin(h / 6 * math.pi), 1),
                        "weatherType": rng.choice([3, 6, 9, 11]),
                        "windSpeedKph": round(15 + rng.uniform(-3, 4)),
                        "gustSpeedKph": round(26 + rng.uniform(-4, 6)),
                        "precipitation": round(rng.choice([0, 0, 0.3, 0.8]), 1),
                        "precipitationProbability": rng.choice([10, 30, 55, 80]),
                        "feelsLikeTemperature": round(12.0 + rng.uniform(-1, 1), 1),
                        "humidity": round(72 + rng.uniform(-6, 6)),
                    }
                    for h in (0, 3, 6, 9)
                ],
            })
        forecasts.append({
            "detailed": {"reports": reports},
            "summary": {"report": {
                "issueDate": _iso(anchor, zulu=True),
                "location": {"name": "London", "country": "United Kingdom",
                             "latitude": LONDON["lat"], "longitude": LONDON["lon"]},
            }},
        })

    aggregated = {"forecasts": forecasts, "location": {"name": "London"},
                  "issueDate": _iso(anchor, zulu=True)}
    observation = {
        "station": {"name": "London Heathrow", "distance": {"km": 22.4, "miles": 13.9},
                    "latitude": 51.479, "longitude": -0.449},
        "observations": [{
            "localTime": anchor.astimezone(tz).strftime("%Y-%m-%dT%H:%M:%S%z"),
            "localDate": anchor.astimezone(tz).date().isoformat(),
            "temperature": {"C": 11, "F": 52},
            "wind": {"windSpeedMph": 9, "windSpeedKph": 15, "windDirection": "SW",
                     "windDirectionFull": "South West",
                     "windDirectionAbbreviation": "SW"},
            "humidityPercent": 79, "pressureMb": 1013, "pressureDirection": "Falling",
            "visibility": "GO", "updateTimestamp": _iso(anchor, zulu=True),
        }],
    }
    locator = {"suggestions": [{
        "id": "2643743", "name": "London", "score": 0.98,
        "geo": {"latitude": LONDON["lat"], "longitude": LONDON["lon"]},
        "container": {"type": "settlement"}, "country": "GB",
        "placeType": "settlement",
    }]}
    return {
        "bbc/aggregated.json": json.dumps(aggregated, indent=2),
        "bbc/observation.json": json.dumps(observation, indent=2),
        "bbc/locator.json": json.dumps(locator, indent=2),
    }


# --- Met Office ---------------------------------------------------------------
def metoffice(anchor: datetime) -> dict[str, str]:
    tz = ZoneInfo(LONDON["tz"])
    rng = _rng(53)
    periods = []
    start = anchor.astimezone(tz).replace(hour=0, minute=0, second=0, microsecond=0)
    for day_index in range(6):
        day = start + timedelta(days=day_index)
        reps = []
        for minutes in range(0, 1440, 180):
            reps.append({
                "$": str(minutes), "G": str(round(18 + rng.uniform(-3, 6))),
                "H": str(round(74 + rng.uniform(-6, 8))),
                "Pp": str(rng.choice([9, 24, 48, 76])),
                "S": str(round(9 + rng.uniform(-2, 4))),
                "T": str(round(11.6 + 4.3 * math.sin((minutes / 60 - 4) / 24 * 2 * math.pi)
                               + rng.uniform(-0.4, 0.4))),
                "V": rng.choice(["GO", "VG", "MO"]),
                "D": rng.choice(["SW", "WSW", "W"]),
                "W": str(rng.choice([3, 7, 8, 10, 12])),
                "U": str(round(max(0, 3.1 * math.sin((minutes / 60 - 6) / 12 * math.pi)), 1)),
                "F": str(round(10.4 + rng.uniform(-1, 1))),
                "R": str(round(rng.choice([0, 0, 0, 0.3, 0.7]), 1)),
            })
        periods.append({"type": "Day", "value": f"{day.date().isoformat()}Z", "Rep": reps})

    forecast = {"SiteRep": {
        "Wx": {"Param": [{"name": "F", "units": "C", "$": "Feels Like Temperature"}]},
        "DV": {
            "dataDate": _iso(anchor, zulu=True),
            "type": "Forecast",
            "Location": {
                "i": "3772", "lat": "51.4790", "lon": "-0.4490", "name": "LONDON/HEATHROW",
                "country": "ENGLAND", "continent": "EUROPE", "elevation": "25.0",
                "Period": periods,
            },
        },
    }}

    sitelist = {"SiteRep": {
        "Wx": {"Param": []},
        "DV": {"dataDate": _iso(anchor, zulu=True), "type": "SiteList", "Location": {
            "Location": [
                {"i": "3772", "lat": "51.4790", "lon": "-0.4490", "name": "LONDON/HEATHROW",
                 "country": "ENGLAND", "continent": "EUROPE", "elevation": "25.0"},
                {"i": "3840", "lat": "51.5050", "lon": "-0.1180", "name": "LONDON",
                 "country": "ENGLAND", "continent": "EUROPE", "elevation": "14.0"},
                {"i": "3503", "lat": "55.1180", "lon": "-3.5560", "name": "EDINBURGH",
                 "country": "SCOTLAND", "continent": "EUROPE", "elevation": "41.0"},
            ]}},
    }}

    observation = {"SiteRep": {
        "Wx": {"Param": []},
        "DV": {"dataDate": _iso(anchor, zulu=True), "type": "Ob", "Location": {
            "i": "3772", "lat": "51.4790", "lon": "-0.4490", "name": "LONDON/HEATHROW",
            "country": "ENGLAND", "continent": "EUROPE", "elevation": "25.0",
            "Period": [{"type": "Day", "value": f"{anchor.astimezone(tz).date().isoformat()}Z",
                        "Rep": [{"$": str(anchor.astimezone(tz).hour * 60),
                                 "T": "11", "D": "SW", "S": "9", "W": "8", "P": "1013",
                                 "H": "79", "V": "GO", "G": "18", "F": "10"}]}],
        }},
    }}

    return {
        "metoffice/forecast.json": json.dumps(forecast, indent=2),
        "metoffice/sitelist.json": json.dumps(sitelist, indent=2),
        "metoffice/observation.json": json.dumps(observation, indent=2),
    }


# --- MSN ----------------------------------------------------------------------
def msn(anchor: datetime) -> dict[str, str]:
    tz = ZoneInfo(LONDON["tz"])
    rng = _rng(61)
    hourly = []
    for i, when, base in _series(anchor, tz, 48):
        hourly.append({
            "valid": when.strftime("%Y-%m-%dT%H:%M:%S"),
            "temp": round(base + 0.3 + rng.uniform(-0.3, 0.3), 1),
            "feels": round(base - 0.6, 1),
            "rh": round(76 + rng.uniform(-5, 5)),
            "cap": rng.choice(["Partly sunny", "Cloudy", "Light rain", "Sunny"]),
            "skyCode": rng.choice([3, 5, 10, 11]),
            "windSpeed": round(14 + rng.uniform(-3, 5), 1),
            "windDir": 230,
            "precipChance": rng.choice([5, 20, 45, 70]),
            "precip": round(rng.choice([0, 0, 0.4, 1.0]), 1),
            "cloudCoverage": rng.choice([40, 65, 90]),
            "uvIndex": round(max(0, 3.3 * math.sin((when.hour - 6) / 12 * math.pi)), 1),
            "visibility": 16.0,
        })
    daily = []
    for i in range(10):
        day = anchor.astimezone(tz) + timedelta(days=i)
        daily.append({
            "date": day.strftime("%Y-%m-%dT07:00:00"),
            "tempHi": round(16.1 + rng.uniform(-1.6, 1.6), 1),
            "tempLo": round(8.1 + rng.uniform(-1, 1), 1),
            "cap": rng.choice(["Partly sunny", "Cloudy", "Rain", "Sunny"]),
            "skyCode": rng.choice([3, 6, 12, 1]),
            "precipChance": rng.choice([10, 35, 60]),
            "precip": round(rng.uniform(0, 3), 1),
            "windSpeed": round(16 + rng.uniform(-4, 5), 1),
            "rh": round(73 + rng.uniform(-6, 6)),
            "uvIndex": round(rng.uniform(1.5, 5.0), 1),
            "sunrise": day.strftime("%Y-%m-%dT05:58:00"),
            "sunset": day.strftime("%Y-%m-%dT21:02:00"),
        })

    payload = {"value": [{"responses": [{"weather": [{
        "current": {
            "created": _iso(anchor, zulu=True),
            "temp": 12.0, "feels": 11.0, "rh": 77, "dewPoint": 8.1,
            "pressure": 1013.5, "windSpeed": 15.0, "windDir": 230, "windGust": 27.0,
            "cloudCoverage": 85, "uvIndex": 2, "visibility": 16.0,
            "cap": "Cloudy", "skyCode": 6, "precip": 0.0,
        },
        "hourly": hourly,
        "daily": daily,
        "sunMoon": {"date": anchor.astimezone(tz).strftime("%Y-%m-%dT12:00:00"),
                    "sunrise": anchor.astimezone(tz).strftime("%Y-%m-%dT05:56:00"),
                    "sunset": anchor.astimezone(tz).strftime("%Y-%m-%dT21:04:00"),
                    "moonrise": anchor.astimezone(tz).strftime("%Y-%m-%dT22:41:00"),
                    "moonset": anchor.astimezone(tz).strftime("%Y-%m-%dT06:12:00"),
                    "moonPhase": "waxing_gibbous"},
        "alerts": [{"id": "msn-alert-1", "title": "Yellow warning of rain",
                    "event": "Rain", "severity": "moderate",
                    "start": _iso(anchor, zulu=True),
                    "end": (anchor + timedelta(hours=12)).astimezone(timezone.utc)
                    .strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "description": "Rain may cause travel disruption in the south east."}],
    }]}]}]}
    return {"msn/overview.json": json.dumps(payload, indent=2)}


# --- NWS ----------------------------------------------------------------------
def nws(anchor: datetime) -> dict[str, str]:
    tz = ZoneInfo(NYC["tz"])
    points = {"properties": {
        "gridId": "OKX", "gridX": 33, "gridY": 35,
        "forecast": "https://api.weather.gov/gridpoints/OKX/33,35/forecast",
        "forecastHourly": "https://api.weather.gov/gridpoints/OKX/33,35/forecast/hourly",
        "timeZone": NYC["tz"],
        "relativeLocation": {"properties": {"city": "New York", "state": "NY"}},
    }}
    periods = []
    start = anchor.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
    phrases = ["Partly Cloudy", "Mostly Cloudy", "Light Rain", "Sunny", "Cloudy"]
    for i in range(72):
        when = start + timedelta(hours=i)
        local = when.astimezone(tz)
        periods.append({
            "number": i + 1, "startTime": when.strftime("%Y-%m-%dT%H:%M:%S+00:00"),
            "isDaytime": 12 <= local.hour <= 18,
            "temperature": round(58 + 9 * math.sin((local.hour - 6) / 24 * 2 * math.pi)),
            "temperatureUnit": "F",
            "windSpeed": "8 to 12 mph", "windDirection": "SW",
            "shortForecast": phrases[i % len(phrases)],
            "detailedForecast": phrases[i % len(phrases)],
            "relativeHumidity": {"value": 68 + (i % 9)},
            "dewpoint": {"value": 9.0},
            "probabilityOfPrecipitation": {"value": (i * 7) % 45},
        })
    alerts = {"features": [{
        "id": "urn:nws:alert:1",
        "properties": {
            "@id": "https://api.weather.gov/alerts/urn:nws:alert:1",
            "event": "Flood Watch", "severity": "Moderate", "urgency": "Expected",
            "certainty": "Likely", "areaDesc": "New York (Manhattan); Bronx",
            "onset": _iso(anchor, zulu=True), "expires": (anchor + timedelta(hours=18))
            .astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "sent": _iso(anchor, zulu=True),
            "description": "Heavy rainfall may cause flooding in low-lying areas.",
            "instruction": "Monitor later forecasts and be alert for possible flood warnings.",
            "headline": "Flood Watch issued for New York City",
            "senderName": "NWS New York NY",
        },
    }]}
    return {
        "nws/points.json": json.dumps(points, indent=2),
        "nws/hourly.json": json.dumps({"properties": {"periods": periods}}, indent=2),
        "nws/alerts.json": json.dumps(alerts, indent=2),
    }


# --- AccuWeather --------------------------------------------------------------
def accuweather(anchor: datetime) -> dict[str, str]:
    tz = ZoneInfo(LONDON["tz"])
    autocomplete = [{
        "key": "328328", "localizedName": "London", "rank": 10, "type": "city",
        "country": {"ID": "GB", "LocalizedName": "United Kingdom"},
        "administrativeArea": {"ID": "ENG", "LocalizedName": "England"},
        "geoPosition": {"Latitude": LONDON["lat"], "Longitude": LONDON["lon"]},
    }]
    rng = _rng(71)
    state = {"props": {"pageProps": {"forecast": {
        "currentConditions": {
            "EpochTime": int(anchor.timestamp()), "WeatherIcon": 7,
            "WeatherText": "Cloudy", "TemperatureSummary": {
                "Past24HourRange": {"Maximum": {"Metric": {"Value": 16.2}},
                                    "Minimum": {"Metric": {"Value": 8.1}}}},
            "Temperature": {"Metric": {"Value": 11.0, "Unit": "C"}},
        },
        "DailyForecasts": [{
            "Date": (anchor.astimezone(tz) + timedelta(days=i)).strftime("%Y-%m-%dT07:00:00%z"),
            "EpochDate": int((anchor + timedelta(days=i)).timestamp()),
            "Temperature": {"Maximum": {"Value": round(16.0 + rng.uniform(-1.4, 1.4), 1),
                                        "Unit": "C"},
                            "Minimum": {"Value": round(8.4 + rng.uniform(-1, 1), 1),
                                        "Unit": "C"}},
            "Day": {"Icon": rng.choice([3, 6, 12, 18]),
                    "IconPhrase": rng.choice(["Partly sunny", "Cloudy", "Showers", "Rain"]),
                    "PrecipitationProbability": rng.choice([10, 30, 60]),
                    "TotalLiquid": {"Value": round(rng.uniform(0, 3), 1)},
                    "Wind": {"Speed": {"Value": 16.0}, "Degrees": {"Value": 225}},
                    "RelativeHumidity": {"Average": 74}},
            "Night": {"Icon": 35, "IconPhrase": "Partly cloudy"},
            "Sun": {
                "Rise": (anchor.astimezone(tz) + timedelta(days=i)).strftime(
                    "%Y-%m-%dT04:5") + f"{i % 9}:00" +
                    (anchor.astimezone(tz) + timedelta(days=i)).strftime("%z"),
                "Set": (anchor.astimezone(tz) + timedelta(days=i)).strftime(
                    "%Y-%m-%dT21:1") + f"{i % 9}:00" +
                    (anchor.astimezone(tz) + timedelta(days=i)).strftime("%z"),
            },
        } for i in range(5)],
        "hourlyForecast": [{
            "EpochDateTime": int((anchor + timedelta(hours=i)).timestamp()),
            "Temperature": {"Value": round(11.0 + 3.5 * math.sin((i % 24 - 4) / 24 * 2 * math.pi), 1)},
            "RealFeelTemperature": {"Value": 10.2},
            "RelativeHumidity": 76, "WindSpeed": {"Value": 14.0},
            "WindGust": {"Value": 26.0}, "WindDirection": {"Degrees": 230},
            "CloudCover": 88, "UVIndex": 1,
            "PrecipitationProbability": rng.choice([10, 40, 70]),
            "WeatherIcon": rng.choice([3, 6, 12, 18]),
            "IsDaylight": 1,
        } for i in range(24)],
    }}}}
    html = (
        "<!doctype html><html><head><title>London Weather - AccuWeather</title></head>"
        "<body><div id=\"__NEXT_DATA__\" type=\"application/json\">"
        + json.dumps(state) +
        "</div><main class=\"template-root\"><h1>London</h1></main></body></html>"
    )
    return {
        "accuweather/autocomplete.json": json.dumps(autocomplete, indent=2),
        "accuweather/three_day.html": html,
    }


# --- Timeanddate --------------------------------------------------------------
def timeanddate(anchor: datetime) -> dict[str, str]:
    tz = ZoneInfo(LONDON["tz"])
    day = anchor.astimezone(tz)
    html = f"""<!doctype html><html><body>
    <table class="zebra">
      <tr><th>Sunrise</th><td>4:43 AM</td></tr>
      <tr><th>Sunset</th><td>9:21 PM</td></tr>
      <tr><th>Daylight hours</th><td>16 hrs 38 mins</td></tr>
      <tr><th>Moonrise</th><td>10:41 PM</td></tr>
      <tr><th>Moonset</th><td>6:12 AM</td></tr>
    </table>
    <p>Sunrise and sunset in London, {day.date().isoformat()}</p>
    </body></html>"""
    return {"timeanddate/sun.html": html}


# --- driver -------------------------------------------------------------------
BUILDERS = (open_meteo, met_no, weather_com, bbc, metoffice, msn, nws, accuweather,
            timeanddate)


def build(anchor: datetime | None = None, root: Path | None = None) -> list[Path]:
    anchor = (anchor or datetime.now(timezone.utc)).replace(microsecond=0)
    root = root or FIXTURE_DIR
    written: list[Path] = []
    for builder in BUILDERS:
        for relative, content in builder(anchor).items():
            path = root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
            written.append(path)
    (root / "GENERATED_AT").write_text(anchor.isoformat(), encoding="utf-8")
    return written


def age_hours(root: Path | None = None) -> float:
    root = root or FIXTURE_DIR
    stamp = root / "GENERATED_AT"
    if not stamp.exists():
        return 1e9
    try:
        generated = datetime.fromisoformat(stamp.read_text(encoding="utf-8").strip())
    except ValueError:
        return 1e9
    return (datetime.now(timezone.utc) - generated).total_seconds() / 3600.0


def ensure_fresh(max_age_hours: float = 6.0, root: Path | None = None) -> bool:
    """Regenerate fixtures when they are missing or stale. Returns True if rewritten."""
    if age_hours(root) <= max_age_hours:
        return False
    build(root=root)
    return True


if __name__ == "__main__":  # pragma: no cover
    paths = build()
    print(f"wrote {len(paths)} fixture files under {FIXTURE_DIR}")
