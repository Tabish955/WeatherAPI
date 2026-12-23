"""Caller-supplied transport.

The usual shape of a weather API is: server has the socket, client has the question.
This module inverts that for the one case where it matters -- a server that cannot reach
the upstream network, and a caller that can.

``GET /v1/plan/open_meteo`` returns the exact URLs the adapter would call. The caller
fetches them, posts the bodies to ``POST /v1/mirror``, and the *same* adapter code parses
them: same validation, same unit handling, same merge policy, same rendering. The only
part that differs from a live request is who opened the socket.

That is not a mock. It is the production parser running over production bytes.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from .http import FetchResult, HttpClient, UpstreamError


class MirrorClient(HttpClient):
    """An :class:`HttpClient` whose responses are supplied by the caller.

    Slots are keyed by the adapter's ``fixture`` argument (``forecast``, ``air``,
    ``marine``, ``geocode``, ``archive``), which is already a stable name for "which
    logical request is this" -- no new vocabulary needed.
    """

    def __init__(self, slots: Mapping[str, Any], settings: Any = None):
        super().__init__(settings=settings)
        self.slots: dict[str, Any] = {k: v for k, v in slots.items() if v is not None}
        self.used: set[str] = set()

    async def client(self):  # pragma: no cover - never used, no sockets here
        raise UpstreamError("mirror", "mirror transport has no socket", kind="mirror")

    async def get(
        self,
        provider: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        ttl_s: float = 600,
        fixture: str | None = None,
        expect: str = "json",
    ) -> FetchResult:
        if fixture not in self.slots:
            raise UpstreamError(
                provider,
                f"mirror: no body supplied for slot {fixture!r} "
                f"(got: {', '.join(sorted(self.slots)) or 'nothing'})",
                kind="mirror",
            )
        body = self.slots[fixture]
        self.used.add(str(fixture))
        text = body if isinstance(body, str) else json.dumps(body)
        return FetchResult(provider, url, 200, text, 0.0)

    async def aclose(self) -> None:  # nothing to close
        return None


__all__ = ["MirrorClient"]
