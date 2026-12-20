"""Readarr: its history's downloads and failures as webhook events (jellyscope/arr/readarr/sync.py _write ->
webhooks/sources.arr_history). Only fresh records (FRESH_HOURS) and at most MAX_PER_RUN in one run: the first sync of
a big history must not send thousands of messages.

Run: .venv/bin/python tests/test_readarr_webhooks.py
"""
from __future__ import annotations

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
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "readarr-webhooks.db")
os.environ["SECRET_KEY"] = "test-secret-key"
os.environ["JELLYSCOPE_DEMO"] = "0"

from jellyscope import db  # noqa: E402
from jellyscope.arr.readarr import sync  # noqa: E402
from jellyscope.webhooks import delivery, sources  # noqa: E402

failures = 0


def check(condition: bool, label: str, detail: str = "") -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label} {detail}")
    if not condition:
        failures += 1


db.init_db()
sent: list[tuple[str, dict[str, Any]]] = []
delivery.emit = lambda event, data: sent.append((event, data))


def events(name: str) -> list[dict[str, Any]]:
    return [data for event, data in sent if event == name]


def row(arr_id: int, event_type: str, hours_ago: float, **values: Any) -> dict[str, Any]:
    when = (datetime.now(UTC) - timedelta(hours=hours_ago)).strftime(db.TIME_FORMAT)
    # Texts empty, numbers none - as on PostgreSQL, which takes no "" for a number.
    numbers = {"item_id", "title_id", "resolution", "artist_id", "author_id", "cf_score"}
    record: dict[str, Any] = {column: None if column in numbers else "" for column in sync.COLUMNS}
    record.update({"arr_id": arr_id, "event_type": event_type, "happened_at": when, "title": f"Title {arr_id}",
                   "quality": "WEBDL-1080p", "size_bytes": 4_000_000_000, "reason": ""} | values)
    return record


def run(rows: list[dict[str, Any]]) -> None:
    """One sync run: its pages share the budget of MAX_PER_RUN messages, a new run starts it afresh."""
    sources._budget.clear()
    sync._write(rows)


IMPORTED, FAILED = "downloadImported", "downloadFailed"
check(sync.WEBHOOK_IMPORTED == frozenset({IMPORTED}) and sync.WEBHOOK_FAILED == frozenset({FAILED}),
      "Readarr's import and failure event types")

run([row(number, IMPORTED, number / 100) for number in range(1, 31)])
imported = events("arr.download.imported")
check(len(imported) == sources.MAX_PER_RUN == 20, "30 fresh imports in one run: 20 messages", f"{len(imported)}")
check(imported and imported[0]["app"] == "readarr" and imported[0]["title"] == "Title 1" and imported[0]["quality"] == "WEBDL-1080p"
      and imported[0]["size_bytes"] == 4_000_000_000, "the newest first, with its app, title, quality and size",
      repr(imported[:1]))

sent.clear()
run([row(number, IMPORTED, number / 100) for number in range(1, 31)])
check(sent == [], "the same records written again: nothing")

run([row(100, IMPORTED, 48)])
check(sent == [], "a record two days old: nothing (old news)")

run([row(101, FAILED, 0.1, reason="No files found are eligible for import")])
failed = events("arr.download.failed")
check(len(failed) == 1 and failed[0]["app"] == "readarr" and failed[0]["reason"] == "No files found are eligible for import",
      "a fresh failure: arr.download.failed with the reason", repr(failed))

sent.clear()
run([row(102, "grabbed", 0.1)])
check(sent == [], "another kind of record: nothing")
run([row(103 + n, sync.IMPORT, 0.1) for n in range(40)])
check(sent == [], "the 40 file imports of one audiobook: nothing (the download's import tells it once)")

print(f"\nDONE - failures: {failures}")
sys.exit(1 if failures else 0)
