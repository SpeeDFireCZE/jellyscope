"""Sonarr: its history's downloads and failures as webhook events (arr/history_sync.py write ->
webhooks/sources.arr_history).

Run: .venv/bin/python tests/test_sonarr_webhooks.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))
sys.path.insert(0, str(PROJECT / "tests"))

_tmp = tempfile.mkdtemp()
os.environ["JELLYFIN_URL"] = "http://127.0.0.1:1"
os.environ["JELLYFIN_API_KEY"] = "test-key"
os.environ["JELLYSCOPE_HOME"] = _tmp
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "sonarr-webhooks.db")
os.environ["SECRET_KEY"] = "test-secret-key"
os.environ["JELLYSCOPE_DEMO"] = "0"

from _arr_webhooks import FAILED, check_history  # noqa: E402

from jellyscope import db  # noqa: E402
from jellyscope.arr.sonarr import sync  # noqa: E402

failures = 0


def check(condition: bool, label: str, detail: str = "") -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label} {detail}")
    if not condition:
        failures += 1


db.init_db()
history = check_history("sonarr", sync, check, "downloadFolderImported")
row, run = history.row, history.run

# A season pack is one download with a record for each episode: 24 messages used up the 20 of the run, and a failed
# download of another series was never told (the audit of 22 Dec 2026, A1-15).
pack = [row(600 + n, "downloadFolderImported", 0.1, title="Severance", title_id=7, item_id=70 + n, download_id="pack-1",
            episode=f"S01E{n:02d}", size_bytes=1_000) for n in range(1, 25)]
told = run([*pack, row(630, FAILED, 0.4, title="Other show", episode="S02E03", download_id="other", reason="corrupt")])
check([(event, data["title"], data["episode"]) for event, data in told]
      == [("failed", "Other show", "S02E03"), ("imported", "Severance", "S01E01-S01E24")],
      "a season pack is one message, and others have room", repr(told)[:300])
check(told and told[-1][1]["size_bytes"] == 24_000, "with the size of all its files", repr(told[-1:]))
told = run([row(640 + n, "downloadFolderImported", 0.1, title="Severance", episode=f"S02E0{n}") for n in (1, 2)])
check(len(told) == 2, "two episodes that share no download are two messages", repr(told))

print(f"\nDONE - failures: {failures}")
sys.exit(1 if failures else 0)
