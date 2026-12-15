# -*- coding: utf-8 -*-
"""One account playing the same title on two devices is two playbacks (audit 14 Dec 2026, A3-04).

The take-over of a running record (meant for two collectors writing one database, each with its own key format)
took ANY active row of the same user and item. With a paused TV and a playing phone of one account on the same
film, each session took the row from the other at every poll: one row, the phone never recorded, the time
counted as paused. A row whose key is in the snapshot belongs to that session and is never taken over.

Run:
    .venv/bin/python tests/test_collector_two_devices.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path
from typing import Any

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))

_tmp = tempfile.mkdtemp()
os.environ["JELLYSCOPE_HOME"] = _tmp
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "two-devices.db")
os.environ["SECRET_KEY"] = "two-devices-test-key-0123456789abcdef"
os.environ["JELLYFIN_URL"] = "http://127.0.0.1:1"
os.environ["JELLYFIN_API_KEY"] = "test-key"

from jellyscope import collector, db  # noqa: E402

failures = 0


def check(condition: bool, label: str, detail: str = "") -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label} {detail if not condition else ''}")
    if not condition:
        failures += 1


def device(session_id: str, paused: bool) -> dict[str, Any]:
    return {"Id": session_id, "UserId": "u1", "UserName": "Eva", "DeviceName": session_id, "Client": "Jellyfin",
            "PlayState": {"PlayMethod": "DirectPlay", "IsPaused": paused, "PositionTicks": 600_000_000},
            "NowPlayingItem": {"Id": "film-1", "Name": "Dune", "Type": "Movie", "RunTimeTicks": 60_000_000_000}}


def age(seconds: int) -> None:
    """As if `seconds` passed since the last poll (the test cannot wait)."""
    with db.connect() as conn:
        for row in conn.execute("SELECT id, last_seen_at FROM playback WHERE is_active = 1").fetchall():
            earlier = (collector._parse(row["last_seen_at"]) - collector.timedelta(seconds=seconds)).strftime(db.TIME_FORMAT)
            conn.execute("UPDATE playback SET last_seen_at = ? WHERE id = ?", (earlier, row["id"]))
        conn.commit()


db.init_db()
snapshot = [device("tv", paused=True), device("phone", paused=False)]
collector._store_sessions(snapshot, 300)
for _ in range(3):
    age(60)
    collector._store_sessions(snapshot, 300)
rows = db.query_all("SELECT session_key, watched_seconds, is_active FROM playback ORDER BY session_key")
keys = [r["session_key"] for r in rows]
check(len(rows) == 2 and any(k.startswith("tv") for k in keys) and any(k.startswith("phone") for k in keys),
      f"two devices are two playbacks ({keys})")
phone = next((r for r in rows if r["session_key"].startswith("phone")), None)
check(phone is not None and phone["watched_seconds"] >= 170, f"the playing phone counts its three minutes ({phone})")
tv = next((r for r in rows if r["session_key"].startswith("tv")), None)
check(tv is not None and tv["watched_seconds"] < 30, f"the paused TV counts none of them ({tv})")

print("--- the take-over itself still works ---")
# Another collector wrote the same playback under another key; this one finds it instead of a duplicate.
with db.connect() as conn:
    conn.execute("UPDATE playback SET session_key = 'old-format-key' WHERE session_key LIKE 'phone%'")
    conn.commit()
age(60)
collector._store_sessions(snapshot, 300)
rows = db.query_all("SELECT session_key FROM playback")
check(len(rows) == 2 and not any(r["session_key"] == "old-format-key" for r in rows),
      f"a row under an unknown key is taken over, no duplicate ({[r['session_key'] for r in rows]})")

print()
print(f"DONE - failures: {failures}")
sys.exit(1 if failures else 0)
