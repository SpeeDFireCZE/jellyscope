"""Seerr: new requests and their changes of state as webhook events (jellyscope/seerr/sync.py ->
webhooks/sources.seerr_changes). Sent after the sync filled in the titles; old requests seen for the first time
(a newly connected Seerr) are no news.

Run: .venv/bin/python tests/test_seerr_webhooks.py
"""
from __future__ import annotations

import asyncio
import copy
import json
import os
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))

_tmp = tempfile.mkdtemp()
os.environ["JELLYFIN_URL"] = "http://127.0.0.1:1"
os.environ["JELLYFIN_API_KEY"] = "test-key"
os.environ["JELLYSCOPE_HOME"] = _tmp
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "seerr-webhooks.db")
os.environ["SECRET_KEY"] = "test-secret-key"
os.environ["JELLYSCOPE_DEMO"] = "0"

import httpx  # noqa: E402

from jellyscope import db, seerr  # noqa: E402
from jellyscope.webhooks import delivery, sources  # noqa: E402

failures = 0


def check(condition: bool, label: str, detail: str = "") -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label} {detail}")
    if not condition:
        failures += 1


db.init_db()
seerr.save_settings(True, "http://nas:5055", "secret-key")
sent: list[tuple[str, dict[str, Any]]] = []
delivery.emit = lambda event, data: sent.append((event, data))
RECORDED = json.loads((PROJECT / "tests" / "seerr_responses" / "request.json").read_text(encoding="utf-8"))["results"]


def events(name: str) -> list[dict[str, Any]]:
    return [data for event, data in sent if event == name]


def request(request_id: int, tmdb: int, status: int, media_status: int, hours_ago: float) -> dict[str, Any]:
    record = copy.deepcopy(RECORDED[0])
    when = (datetime.now(UTC) - timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    record.update(id=request_id, status=status, createdAt=when, updatedAt=when)
    record["media"] = {**record["media"], "tmdbId": tmdb, "status": media_status, "jellyfinMediaId": None}
    return record


def fake(requests: list[dict[str, Any]]) -> httpx.MockTransport:
    def handler(http: httpx.Request) -> httpx.Response:
        path = http.url.path.split("/api/v1/", 1)[-1]
        if path == "request":
            take, skip = int(http.url.params["take"]), int(http.url.params["skip"])
            return httpx.Response(200, json={"pageInfo": {"pages": 1, "pageSize": take, "results": len(requests), "page": 1},
                                             "results": requests[skip:skip + take]})
        if path.startswith("request/"):
            found = next((r for r in requests if r["id"] == int(path.split("/")[1])), None)
            return httpx.Response(200, json=found) if found else httpx.Response(404)
        if path.startswith("movie/"):
            return httpx.Response(200, json={"title": f"Film {path.split('/')[1]}"})
        return httpx.Response(404)
    return httpx.MockTransport(handler)


def sync(requests: list[dict[str, Any]]) -> None:
    sent.clear()
    asyncio.run(seerr.synchronize(transport=fake(requests)))


old = [request(100 + n, 5000 + n, 5, 5, 24 * 30) for n in range(30)]
sync(old)
check(events("seerr.request.new") == [] and events("seerr.request.status") == [],
      "a newly connected Seerr with 30 old requests: no news")

fresh = request(200, 7000, 1, 2, 0.2)
sync(old + [fresh])
new = events("seerr.request.new")
check(len(new) == 1 and new[0]["title"] == "Film 7000" and new[0]["type"] == "movie" and new[0]["requested_by"] == "jana"
      and new[0]["status"] == "pending", "a fresh request: seerr.request.new with its title (looked up by the sync)",
      repr(new))
check(events("seerr.request.status") == [], "and no change of state")

sync(old + [fresh])
check(sent == [], "the same requests again: nothing")

sync(old + [dict(fresh, status=2)])
changed = events("seerr.request.status")
check(len(changed) == 1 and changed[0]["from"] == "pending" and changed[0]["to"] == "approved"
      and changed[0]["title"] == "Film 7000", "approved: seerr.request.status from pending to approved", repr(changed))

sync(old + [dict(fresh, status=2, media={**fresh["media"], "status": 5})])
changed = events("seerr.request.status")
check(len(changed) == 1 and changed[0]["from"] == "approved" and changed[0]["to"] == "available",
      "the title arrived: to available", repr(changed))

many = [request(300 + n, 8000 + n, 1, 2, 0.1) for n in range(25)]
sync(old + [dict(fresh, status=2, media={**fresh["media"], "status": 5})] + many)
check(len(events("seerr.request.new")) == sources.MAX_PER_RUN, "25 fresh requests at once: at most 20 messages",
      f"{len(events('seerr.request.new'))}")

print(f"\nDONE - failures: {failures}")
sys.exit(1 if failures else 0)
