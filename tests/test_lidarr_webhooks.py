"""Lidarr: its history's downloads and failures as webhook events (arr/history_sync.py write ->
webhooks/sources.arr_history).

Run: .venv/bin/python tests/test_lidarr_webhooks.py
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
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "lidarr-webhooks.db")
os.environ["SECRET_KEY"] = "test-secret-key"
os.environ["JELLYSCOPE_DEMO"] = "0"

from _arr_webhooks import check_history  # noqa: E402

from jellyscope import db  # noqa: E402
from jellyscope.arr.lidarr import sync  # noqa: E402

failures = 0


def check(condition: bool, label: str, detail: str = "") -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label} {detail}")
    if not condition:
        failures += 1


db.init_db()
history = check_history("lidarr", sync, check, "downloadImported")
row, run = history.row, history.run

# The import of a whole album carries no size, its tracks do (the audit of 22 Dec 2026, A1-07).
tracks = [row(600 + n, "trackFileImported", 0.1, title="Mezzanine", artist="Massive Attack", download_id="album-1",
              size_bytes=30_000_000) for n in range(11)]
other = row(620, "trackFileImported", 0.1, title="Protection", artist="Massive Attack", download_id="album-2", size_bytes=5)
told = run([*tracks, other, row(621, "downloadImported", 0.05, title="Mezzanine", artist="Massive Attack",
                                download_id="album-1", size_bytes=None)])
check(len(told) == 1 and told[0][1]["size_bytes"] == 330_000_000 and told[0][1]["artist"] == "Massive Attack",
      "an album is one message with the size of its tracks", repr(told))

print(f"\nDONE - failures: {failures}")
sys.exit(1 if failures else 0)
