"""Radarr: its history's downloads and failures as webhook events (arr/history_sync.py write ->
webhooks/sources.arr_history).

Run: .venv/bin/python tests/test_radarr_webhooks.py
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
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "radarr-webhooks.db")
os.environ["SECRET_KEY"] = "test-secret-key"
os.environ["JELLYSCOPE_DEMO"] = "0"

from _arr_webhooks import check_history  # noqa: E402

from jellyscope import db  # noqa: E402
from jellyscope.arr.radarr import sync  # noqa: E402

failures = 0


def check(condition: bool, label: str, detail: str = "") -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label} {detail}")
    if not condition:
        failures += 1


db.init_db()
history = check_history("radarr", sync, check, "downloadFolderImported")

# One download may hold several movies: each is its own message.
told = history.run([history.row(600 + n, "downloadFolderImported", 0.1, title=f"Part {n}", download_id="trilogy") for n in (1, 2, 3)])
check(sorted(data["title"] for _, data in told) == ["Part 1", "Part 2", "Part 3"], "three movies of one download: three messages",
      repr(told))

print(f"\nDONE - failures: {failures}")
sys.exit(1 if failures else 0)
