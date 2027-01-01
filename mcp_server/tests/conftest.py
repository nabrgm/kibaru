"""A stand-in for Kibaru that serves answers saved from the real site on January 1, 2027.

any_word_*.json is older (December 30, 2026): a search that fell back to any of the words, which
Kibaru still does when no report holds them all.
The fixtures keep only some of the reports, and the fields the server reads. The transcripts are
shortened, and one subtitle line is made up.
"""
from __future__ import annotations

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

import client  # noqa: E402
import server  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures"


def load(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


SEARCHES = {data["query"]: data for data in (load(p.stem) for p in FIXTURES.glob("search_*.json"))}
STORIES = {data["id"]: data for data in (load(p.stem) for p in FIXTURES.glob("story_*.json"))}


class FakeKibaru:
    def __init__(self) -> None:
        self.requests: list[str] = []
        self.fail_with: list[int] = []  # status codes to answer first
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                fake.requests.append(unquote(self.path.replace("+", " ")))
                status, body = (fake.fail_with.pop(0), {}) if fake.fail_with else fake.answer(self.path)
                self.send_response(status)
                self.end_headers()
                self.wfile.write(json.dumps(body).encode())

            def log_message(self, *args) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def answer(self, raw_path: str) -> tuple[int, dict]:
        url = urlparse(raw_path)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        if url.path == "/api/stats":
            return 200, {"max_date": "2026-12-29"}
        if url.path == "/api/search":
            saved = SEARCHES.get(query["q"], {"results": [], "total": 0})
            hits = [r for r in saved["results"] if r["date"] >= query.get("from", "")]
            start = int(query.get("offset", 0))
            total = saved["total"] if len(hits) == len(saved["results"]) else len(hits)
            page = hits[start : start + int(query["limit"])]
            return 200, {**saved, "total": total, "results": page, "inferred_from": query.get("from", "")}
        story = STORIES.get(unquote(url.path).removeprefix("/api/story/"))
        return (200, story) if story else (404, {})


@pytest.fixture
def kibaru(monkeypatch):
    fake = FakeKibaru()
    monkeypatch.setattr(client, "MIN_GAP_S", 0.0)
    monkeypatch.setattr(client, "RETRY_AFTER_S", 0.0)
    monkeypatch.setattr(server, "kibaru", client.KibaruClient(fake.url))
    yield fake
    fake.server.shutdown()
