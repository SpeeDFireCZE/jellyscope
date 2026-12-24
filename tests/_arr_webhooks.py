"""The shared checks of an *Arr app's history as webhook events: a finished and a failed download
(arr/history_sync.py write -> webhooks/sources.arr_history). Each tests/test_<app>_webhooks.py runs them over
its own sync and over the answers recorded from its app.
"""
from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType
from typing import Any

from jellyscope import db, services
from jellyscope.webhooks import delivery, sources

FAILED = "downloadFailed"
NUMBERS = {"item_id", "title_id", "resolution", "artist_id", "author_id", "cf_score", "file_id"}


def at(hours_ago: float) -> str:
    return (datetime.now(UTC) - timedelta(hours=hours_ago)).strftime(db.TIME_FORMAT)


class History:
    """One app's sync with what it sends caught."""

    def __init__(self, app: str, sync: ModuleType) -> None:
        self.app, self.sync = app, sync
        self.sent: list[tuple[str, dict[str, Any]]] = []
        delivery.emit = lambda event, data: self.sent.append((event, data))

    def row(self, arr_id: int, event_type: str, hours_ago: float, **values: Any) -> dict[str, Any]:
        # Texts empty, numbers none - as on PostgreSQL, which takes no "" for a number.
        record: dict[str, Any] = {column: None if column in NUMBERS else "" for column in self.sync.HISTORY.columns}
        record.update({"arr_id": arr_id, "event_type": event_type, "happened_at": at(hours_ago), "title": f"Title {arr_id}",
                       "quality": "WEBDL-1080p", "size_bytes": 4_000_000_000, "download_id": None} | values)
        return record

    def run(self, *pages: list[dict[str, Any]], result: str = "ok") -> list[tuple[str, dict[str, Any]]]:
        """One run of the sync: its pages, and its end as the sync writes it. Returns the downloads it told about."""
        self.sent.clear()
        for rows in pages:
            self.sync.HISTORY.write(rows)
        if result == "ok":
            db.set_setting(f"arr_{self.app}_last_sync", db.utcnow())
        services.write_state(f"arr_{self.app}_state", result, 0, None if result == "ok" else RuntimeError("down"))
        return [(event.removeprefix("arr.download."), data) for event, data in self.sent if event.startswith("arr.download.")]


def check_history(app: str, sync: ModuleType, check: Callable[..., None], imported: str) -> History:
    history = History(app, sync)
    row, run = history.row, history.run
    check(sync.HISTORY.imported == frozenset({imported}), f"{app}: the event type of its import")

    # The first sync brings the whole history of the app - of a new one, or after "Delete downloaded data" the same once
    # more (the audit of 22 Dec 2026, A1-15).
    check(run([row(number, imported, number / 100) for number in range(1, 31)]) == [],
          "the first sync: the app's past is no news, however fresh")

    told = run([row(100 + number, imported, number / 100) for number in range(1, 16)],
               [row(200 + number, imported, number / 100) for number in range(1, 16)])
    check(len(told) == sources.MAX_PER_RUN == 20, "30 fresh imports in two pages of one run: 20 messages", str(len(told)))
    first = told[0][1] if told else {}
    check(first.get("app") == app and first.get("quality") == "WEBDL-1080p" and first.get("size_bytes") == 4_000_000_000,
          "with the app, the quality and the size", repr(first))
    told = run([row(300 + number, imported, number / 100) for number in range(1, 26)])
    check(len(told) == 20 and told[-1][1]["title"] == "Title 301" and told[0][1]["title"] == "Title 320",
          "the next run has its own 20: the newest ones, the oldest of them first",
          f"{len(told)} {[data['title'] for _, data in told][:1]}")
    check(run([row(300 + number, imported, number / 100) for number in range(1, 26)]) == [], "the same records again: nothing")

    # A failed download and its replacement come in one hourly sync: the last word was "failed" (A1-08).
    told = run([row(400, imported, 0.1, title="Second try"), row(401, FAILED, 0.5, title="First try", reason="corrupt")])
    check([event for event, _ in told] == ["failed", "imported"], "in the order they happened", repr(told))
    check(all(datetime.strptime(data["happened_at"], "%Y-%m-%dT%H:%M:%SZ") for _, data in told if "happened_at" in data)
          and all("happened_at" in data for _, data in told), "each with its own time", repr(told))

    check(run([row(410, imported, 48)]) == [], "a record two days old: nothing (the last sync was a moment ago)")
    # The app was away for 10 hours: every failed run moved "the previous sync", so what happened meanwhile was old (A1-15).
    db.set_setting(f"arr_{app}_last_sync", at(10))
    run(result="error"), run(result="error")
    check(len(run([row(411, imported, 8)])) == 1, "since the last sync that worked, not the last try")

    # The answers recorded from the app: a failure says why in `message`, `reason` belongs to deleted files (A1-07).
    records = json.loads((Path(__file__).parent / f"{app}_responses" / "history_since.json").read_text(encoding="utf-8"))
    failure = next(r for r in records if r["eventType"] == FAILED)
    told = run([sync.event_from_history(failure) | {"arr_id": 500, "happened_at": at(0.1)}])
    check(len(told) == 1 and told[0][1]["reason"] == failure["data"]["message"] != "", "a failure says why", repr(told))

    check(run([row(501, "grabbed", 0.1)]) == [], "another kind of record: nothing")
    return history
