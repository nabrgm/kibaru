"""Small, polite reader for Kibaru's public API (standard library only)."""
from __future__ import annotations

import http.client
import json
import os
import threading
import time
import urllib.error
import urllib.request
from typing import Any
from urllib.parse import quote, urlencode

DEFAULT_BASE_URL = "https://kibaru-ml.vercel.app"
USER_AGENT = "kibaru-mcp/0.1"
TIMEOUT_S = 20
MIN_GAP_S = 1.0  # Kibaru is one person's free project: at most one request a second.
RETRY_AFTER_S = 3.0
CACHE_S = 600
CACHE_MAX = 64
NETWORK_ERRORS = (OSError, http.client.HTTPException)  # OSError covers URLError and timeouts


class KibaruError(Exception):
    """Kibaru could not answer. Never to be read as "nothing found"."""


class KibaruClient:
    def __init__(self, base_url: str | None = None) -> None:
        self.base_url = (base_url or os.environ.get("KIBARU_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
        self._lock = threading.Lock()
        self._last_request = 0.0
        self._cache: dict[str, tuple[float, dict[str, Any]]] = {}

    def search(self, q: str, date_from: str = "", date_to: str = "", limit: int = 60, offset: int = 0) -> dict[str, Any]:
        # Always by relevance: sorted by date, Kibaru puts one-word matches from last night first.
        params = {"q": q, "from": date_from, "to": date_to, "sort": "relevance", "limit": limit, "offset": offset}
        return self._get("/api/search?" + urlencode({k: v for k, v in params.items() if v not in ("", 0)}), "results")

    def story(self, story_id: str) -> dict[str, Any]:
        return self._get("/api/story/" + quote(story_id, safe=""), "utterances")

    def newest_broadcast(self) -> str:
        return self._get("/api/stats", "max_date")["max_date"]

    def _get(self, path: str, expected: str) -> dict[str, Any]:
        with self._lock:  # one request at a time, even if the agent calls tools in parallel
            cached = self._cache.get(path)
            if cached and time.monotonic() - cached[0] < CACHE_S:
                return cached[1]
            data = self._fetch_twice(path)
            if expected not in data:
                raise KibaruError(f"Kibaru's answer has no '{expected}'. Its API may have changed.")
            if len(self._cache) >= CACHE_MAX:
                self._cache.pop(next(iter(self._cache)))
            self._cache[path] = (time.monotonic(), data)
            return data

    def _fetch_twice(self, path: str) -> dict[str, Any]:
        """One retry on an outage: the archive takes a moment to load after a restart."""
        try:
            return self._fetch(path)
        except NETWORK_ERRORS as exc:
            if isinstance(exc, urllib.error.HTTPError) and exc.code < 500:
                raise KibaruError(_explain(exc)) from exc
        time.sleep(RETRY_AFTER_S)
        try:
            return self._fetch(path)
        except NETWORK_ERRORS as exc:
            raise KibaruError(_explain(exc)) from exc

    def _fetch(self, path: str) -> dict[str, Any]:
        time.sleep(max(0.0, self._last_request + MIN_GAP_S - time.monotonic()))
        request = urllib.request.Request(self.base_url + path, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:
                data = json.loads(response.read().decode("utf-8"))
        except ValueError as exc:
            raise KibaruError("Kibaru answered with something that is not JSON. Its API may have changed.") from exc
        finally:
            self._last_request = time.monotonic()
        return data if isinstance(data, dict) else {}


def _explain(exc: Exception) -> str:
    if isinstance(exc, urllib.error.HTTPError):
        if exc.code == 404:
            return "Kibaru has no such page. For a report, use an id exactly as a search returned it."
        if exc.code == 429:
            return "Kibaru asked to slow down (429). Stop calling it for this run and say so."
        return f"Kibaru answered with an error ({exc.code}). This does not mean that nothing was found."
    return f"Kibaru could not be reached ({exc}). This does not mean that nothing was found."
