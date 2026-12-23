"""A small SQLite response cache with HTTP conditional-GET support.

Why SQLite instead of a dict: the engine runs as a long-lived server, and the expensive
resource is the upstream provider, not our process. Persisting responses (plus ETags)
means a restart does not re-poll accuweather, and stale entries can be revalidated with
``If-None-Match`` instead of downloaded again -- which is both faster and considerably
better manners.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_SCHEMA = """
CREATE TABLE IF NOT EXISTS responses (
    key         TEXT PRIMARY KEY,
    provider    TEXT NOT NULL,
    url         TEXT NOT NULL,
    body        TEXT NOT NULL,
    etag        TEXT,
    last_modified TEXT,
    status      INTEGER,
    stored_at   REAL NOT NULL,
    expires_at  REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_responses_provider ON responses(provider);
CREATE TABLE IF NOT EXISTS metrics (
    provider    TEXT NOT NULL,
    event       TEXT NOT NULL,
    count       INTEGER NOT NULL DEFAULT 0,
    last_at     REAL,
    PRIMARY KEY (provider, event)
);
"""


@dataclass
class CacheEntry:
    key: str
    body: str
    etag: str | None
    last_modified: str | None
    status: int
    stored_at: float
    expires_at: float

    @property
    def fresh(self) -> bool:
        return time.time() < self.expires_at

    @property
    def age_s(self) -> float:
        return time.time() - self.stored_at


class ResponseCache:
    def __init__(self, path: str | Path, enabled: bool = True):
        self.enabled = enabled
        self.path = Path(path)
        self._lock = threading.Lock()
        self._conn: sqlite3.Connection | None = None
        if self.enabled:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._conn = sqlite3.connect(self.path, check_same_thread=False)
            self._conn.executescript(_SCHEMA)
            self._conn.commit()

    # --- raw entry access --------------------------------------------------
    def get(self, key: str) -> CacheEntry | None:
        if not self._conn:
            return None
        with self._lock:
            row = self._conn.execute(
                "SELECT key, body, etag, last_modified, status, stored_at, expires_at "
                "FROM responses WHERE key = ?", (key,)).fetchone()
        if not row:
            return None
        return CacheEntry(*row)

    def put(self, key: str, provider: str, url: str, body: str, ttl_s: float,
            status: int = 200, etag: str | None = None,
            last_modified: str | None = None) -> None:
        if not self._conn:
            return
        now = time.time()
        with self._lock:
            self._conn.execute(
                "INSERT INTO responses (key, provider, url, body, etag, last_modified, "
                "status, stored_at, expires_at) VALUES (?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(key) DO UPDATE SET body=excluded.body, etag=excluded.etag, "
                "last_modified=excluded.last_modified, status=excluded.status, "
                "stored_at=excluded.stored_at, expires_at=excluded.expires_at",
                (key, provider, url, body, etag, last_modified, status, now, now + ttl_s))
            self._conn.commit()

    def touch(self, key: str, ttl_s: float) -> None:
        """Extend a revalidated entry without rewriting the body."""
        if not self._conn:
            return
        with self._lock:
            self._conn.execute("UPDATE responses SET expires_at = ?, stored_at = ? WHERE key = ?",
                               (time.time() + ttl_s, time.time(), key))
            self._conn.commit()

    def delete(self, key: str) -> None:
        if not self._conn:
            return
        with self._lock:
            self._conn.execute("DELETE FROM responses WHERE key = ?", (key,))
            self._conn.commit()

    def purge_expired(self, older_than_s: float = 0) -> int:
        if not self._conn:
            return 0
        cutoff = time.time() - older_than_s
        with self._lock:
            cur = self._conn.execute("DELETE FROM responses WHERE expires_at < ?", (cutoff,))
            self._conn.commit()
            return cur.rowcount

    def stats(self) -> dict[str, Any]:
        if not self._conn:
            return {"enabled": False}
        with self._lock:
            total = self._conn.execute("SELECT COUNT(*) FROM responses").fetchone()[0]
            by_provider = dict(self._conn.execute(
                "SELECT provider, COUNT(*) FROM responses GROUP BY provider").fetchall())
        return {"enabled": True, "path": str(self.path), "entries": total,
                "by_provider": by_provider}

    # --- counters ----------------------------------------------------------
    def bump(self, provider: str, event: str, n: int = 1) -> None:
        if not self._conn:
            return
        with self._lock:
            self._conn.execute(
                "INSERT INTO metrics (provider, event, count, last_at) VALUES (?,?,?,?) "
                "ON CONFLICT(provider, event) DO UPDATE SET count = count + ?, last_at = ?",
                (provider, event, n, time.time(), n, time.time()))
            self._conn.commit()

    def metrics(self) -> dict[str, dict[str, int]]:
        if not self._conn:
            return {}
        with self._lock:
            rows = self._conn.execute("SELECT provider, event, count FROM metrics").fetchall()
        out: dict[str, dict[str, int]] = {}
        for provider, event, count in rows:
            out.setdefault(provider, {})[event] = count
        return out

    def close(self) -> None:
        if self._conn:
            self._conn.close()
            self._conn = None


def dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), default=str)
