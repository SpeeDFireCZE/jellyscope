"""Readarr: its history's downloads and failures as webhook events (arr/history_sync.py write ->
webhooks/sources.arr_history).

Run: .venv/bin/python tests/test_readarr_webhooks.py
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
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "readarr-webhooks.db")
os.environ["SECRET_KEY"] = "test-secret-key"
os.environ["JELLYSCOPE_DEMO"] = "0"

from _arr_webhooks import check_history  # noqa: E402

from jellyscope import db  # noqa: E402
from jellyscope.arr.readarr import sync  # noqa: E402

failures = 0


def check(condition: bool, label: str, detail: str = "") -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label} {detail}")
    if not condition:
        failures += 1


db.init_db()
history = check_history("readarr", sync, check, "downloadImported")
row, run = history.row, history.run

# The import of a download carries no size, its files do (the audit of 22 Dec 2026, A1-07).
files = [row(600 + n, sync.IMPORT, 0.1, title="Dune", author="Frank Herbert", download_id="book-1", size_bytes=1_000_000)
         for n in range(40)]
check(run(files) == [], "the 40 file imports of one audiobook: nothing (the download's import tells it once)")
files = [row(700 + n, sync.IMPORT, 0.1, title="Dune", author="Frank Herbert", download_id="book-2", size_bytes=1_000_000)
         for n in range(40)]
told = run([*files, row(750, "downloadImported", 0.05, title="Dune", author="Frank Herbert", download_id="book-2", size_bytes=None)])
check(len(told) == 1 and told[0][1]["size_bytes"] == 40_000_000 and told[0][1]["author"] == "Frank Herbert",
      "an audiobook is one message with the size of its files", repr(told))

print(f"\nDONE - failures: {failures}")
sys.exit(1 if failures else 0)
