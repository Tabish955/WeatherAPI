"""Timeanddate.com -- astronomy cross-check.

timeanddate.com publishes no JSON API, so this adapter treats the page as a document
and extracts labelled times ("Sunrise", "Sunset", "Moonrise", "Moonset", "Daylight
hours") by looking for the label and then the nearest time token after it. That is
markup-independent enough to survive a redesign of the surrounding table, and it fails
loudly (a warning, not an exception) when it cannot find a label.

Why keep it at all when we solve the astronomy locally in
:mod:`weatherapi.core.astro`? Because a second opinion is exactly what an evidence-led
API should offer: the local solver is the answer we serve, and timeanddate is the
witness we publish when the two disagree.

Endpoint evidence: `docs/ENDPOINTS.md#timeanddate` (HTML-derived: inferred, opt-in).
"""

from __future__ import annotations

import re
from datetime import date as Date
from datetime import datetime, time as Time
from zoneinfo import ZoneInfo

from ..core.models import Astro, GeoPoint
from .base import Meta, Provider, ProviderPayload, Section

SUN = "https://www.timeanddate.com/sun/{slug}"

TIME_TOKEN = re.compile(r"\b(\d{1,2}):(\d{2})\s*(AM|PM|am|pm)?\b")
LABELS = {
    "sunrise": ("sunrise", "Sunrise"),
    "sunset": ("sunset", "Sunset"),
    "moonrise": ("moonrise", "Moonrise"),
    "moonset": ("moonset", "Moonset"),
}
_TAG = re.compile(r"<[^>]+>")


def _slug(loc: GeoPoint) -> str | None:
    if "timeanddate" in loc.ids:
        return loc.ids["timeanddate"]
    if not loc.name:
        return None
    name = re.sub(r"[^a-z0-9]+", "-", loc.name.lower()).strip("-")
    if loc.country:
        country = re.sub(r"[^a-z0-9]+", "-", loc.country.lower()).strip("-")
        return f"{country}/{name}"
    return name


def _text(html: str) -> str:
    return _TAG.sub(" ", html)


def _time_after(text: str, labels: tuple[str, ...], tz: ZoneInfo,
                day: Date, *, search_from: int = 0) -> tuple[datetime | None, int]:
    for label in labels:
        idx = text.find(label, search_from)
        if idx == -1:
            continue
        window = text[idx: idx + 240]
        match = TIME_TOKEN.search(window)
        if not match:
            continue
        hour, minute, meridiem = int(match.group(1)), int(match.group(2)), match.group(3)
        if meridiem:
            if meridiem.lower() == "pm" and hour != 12:
                hour += 12
            if meridiem.lower() == "am" and hour == 12:
                hour = 0
        try:
            return datetime.combine(day, Time(hour, minute), tzinfo=tz), idx + len(label)
        except ValueError:
            continue
    return None, 0


class TimeAndDate(Provider):
    meta = Meta(
        id="timeanddate",
        name="Timeanddate.com",
        site="https://www.timeanddate.com/",
        docs="https://www.timeanddate.com/sun/",
        attribution="Times cross-checked against timeanddate.com",
        license="timeanddate.com terms; scraping is not permitted for redistribution",
        auth="none",
        capabilities=(Section.ASTRO,),
        weight=0.6,
        rate_limit="Treat as hostile: 1 request / location / hour, opt-in only",
        status="experimental",
        evidence="inferred",
        notes="HTML-derived. Off by default; serves as a witness for the local solver.",
    )

    async def fetch(self, loc: GeoPoint, want: set[str], *, hours: int,
                    days: int) -> ProviderPayload:
        payload = self.payload()
        if Section.ASTRO not in want:
            return payload
        slug = _slug(loc)
        if not slug:
            return payload
        tz = ZoneInfo(loc.timezone) if loc.timezone else ZoneInfo("UTC")
        res = await self.client.get(
            "timeanddate", SUN.format(slug=slug), ttl_s=self.settings.ttl_astro_s,
            fixture="sun", expect="html")
        payload.raw_url = str(res.url)
        payload.cached = res.cached
        payload.fixture = res.fixture
        payload.latency_ms = res.elapsed_ms
        text = _text(res.text)
        today = datetime.now(tz).date()

        astro = Astro(date=today, timezone=str(tz), computed=False)
        cursor = 0
        for field, labels in LABELS.items():
            value, cursor = _time_after(text, labels, tz, today, search_from=0)
            setattr(astro, field, value)
        length = re.search(r"Daylight hours[^0-9]{0,40}(\d+)\s*(hr|hours)[^0-9]{0,10}(\d+)?",
                           text)
        if length:
            hours_part = int(length.group(1))
            minutes_part = int(length.group(3) or 0)
            astro.day_length_seconds = (hours_part * 60 + minutes_part) * 60

        if astro.sunrise or astro.sunset:
            payload.astro = [astro]
            payload.sections.add(Section.ASTRO)
        else:
            payload.warnings.append("timeanddate: could not locate sunrise/sunset on the page")
        return payload


__all__ = ["TimeAndDate"]
