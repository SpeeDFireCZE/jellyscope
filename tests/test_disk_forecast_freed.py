# -*- coding: utf-8 -*-
r"""When a disk runs out of space after space was freed on it (the owner, 6 Dec 2026).

The owner moved data off a disk Jellyfin reports, and its forecast disappeared: the pace came from the period's
first and last snapshot, so a disk with more free space at the end than at the start looked like it was emptying
for the whole period (90 days), even while it filled again. Now, when the period's pace says "emptying" and space
was freed in it (a move, a deletion of at least 1 GiB at once), the freed space is taken out and the pace is what
the disk used apart from it; a disk without a forecast says why instead of a bare dash. The pace over the whole
period stays otherwise (the code review, 6 Dec 2026: counting from the last freeing alone broke regular clean-ups
and one-day blips):

A) filling, then a move: a forecast without the move, the same on the card, in runs_out_first and in the disk's
   Library growth; the move today gives one at once;
B) a regular clean-up (a sawtooth) and a one-day blip keep the pace over the whole period;
C) a disk that only had space freed, one that does not fill, one with a single snapshot - each says why;
   a past period before the disk's first snapshot says nothing.

Run:
    .venv/bin/python tests/test_disk_forecast_freed.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))
sys.path.insert(0, str(PROJECT / "tests"))

_tmp = tempfile.mkdtemp()
os.environ["JELLYSCOPE_HOME"] = _tmp
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "disk-forecast-freed.db")
os.environ["SECRET_KEY"] = "test-key-disk-forecast-freed-0123456789"
os.environ["JELLYFIN_URL"] = "http://127.0.0.1:1"
os.environ["JELLYFIN_API_KEY"] = "test-key"

from fastapi.testclient import TestClient  # noqa: E402

from jellyscope import accounts, db, formatting, scanner, stats, web  # noqa: E402

failures = 0
GB = 1024 ** 3
TB = 1024 ** 4
db.init_db()
db.set_setting(scanner.CONVERTED_KEY, "1")
TODAY = datetime.now(formatting.zone()).date()


def check(condition: Any, label: str, detail: str = "") -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label} {detail if not condition else ''}")
    if not condition:
        failures += 1


def day(ago: int) -> str:
    return (TODAY - timedelta(days=ago)).isoformat()


def snapshot(ago: int, free: int, total: int = 4 * TB) -> None:
    """One day's snapshot of the disk /mnt/a as Jellyfin reports it (free and used)."""
    scanner.remember_folders({"Libraries": [{"Name": "Filmy", "Folders": [
        {"Path": "/media/movies", "FreeSpace": free, "UsedSpace": total - free, "StorageType": "Fixed",
         "DeviceId": "/mnt/a"}]}]})
    db.forget_settings()
    scanner.write_disk_snapshot(day(ago))


def card() -> dict[str, Any]:
    db.forget_settings()
    return {row["key"]: row for row in stats.disks_overview(90, stats.library_growth, stats.disk_growth)["disks"]}["/mnt/a"]


def clear() -> None:
    with db.connect() as conn:
        conn.execute("DELETE FROM library_disk_snapshot")
        conn.commit()


print("--- A) filling, then a move ---")
# Filling 10 GB a day for 20 days, then 790 GB moved away, then filling 20 GB a day for 5 days.
free = 2 * TB
for ago in range(30, 9, -1):
    snapshot(ago, free)
    free -= 10 * GB
free += 800 * GB
for ago in range(5, -1, -1):
    snapshot(ago, free)
    free -= 20 * GB
free += 20 * GB                                    # the last snapshot's free space
row = card()
check(row["days_left"] is not None and abs(row["daily"] - 10 * GB) < GB and row["days_left"] == int(free / row["daily"])
      and row.get("forecast_note") is None, "a forecast without the move: 300 GB used over 30 days", f"({row['daily']} {row['days_left']})")
first = stats.runs_out_first(90)
check(first is not None and first["days_left"] == row["days_left"], "runs_out_first says the same", f"({first})")
chart = stats.disk_growth(90, "/mnt/a")
check(chart.get("days_left") == row["days_left"], f"the disk's Library growth says the same ({chart.get('days_left')})")

clear()
free = 2 * TB
for ago in range(10, 0, -1):
    snapshot(ago, free)
    free -= 10 * GB
snapshot(0, free + 800 * GB)
row = card()
check(row["days_left"] is not None and abs(row["daily"] - 9 * GB) < GB, "the move today: a forecast at once",
      f"({row.get('daily')} {row.get('days_left')} {row.get('forecast_note')})")

print("--- B) a regular clean-up and a one-day blip keep the whole period's pace ---")
clear()
free = 2 * TB
for ago in range(30, -1, -1):
    snapshot(ago, free)
    free -= 20 * GB
    if ago % 5 == 0:
        free += 50 * GB                                # every five days a clean-up frees 50 GB
row = card()
expected = (2 * TB - row["free"]) / 30
check(row["days_left"] is not None and abs(row["daily"] - expected) < GB,
      f"a sawtooth: the net pace, not only the days since the last clean-up ({row['daily'] / GB:.1f} vs {expected / GB:.1f} GB)")
clear()
free = 2 * TB
for ago in range(30, -1, -1):
    snapshot(ago, free + (300 * GB if ago == 20 else 0))
    free -= 2 * GB
row = card()
check(row["days_left"] is not None and abs(row["daily"] - 2 * GB) < GB / 4, f"a one-day blip changes nothing ({row['daily'] / GB:.2f} GB)")

# A disk that only cycles (a download or backup disk cleaned every week) and whose period ends right after a clean-up:
# its net use is zero or less, and the freed space must not be thrown away then - the writes alone forecast a disk
# that never fills (the audit of 14 Dec 2026, A8-01). Only ONE freeing in the period is a move to discount.
clear()
free = 2 * TB
for ago in range(30, -1, -1):
    free -= 30 * GB                                    # written since yesterday
    if ago % 7 == 0:
        free += 210 * GB                               # every week the 210 GB written are cleaned away
    snapshot(ago, free)                                # the last one right after a clean-up
row = card()
check(row["days_left"] is None and row.get("forecast_note") == "not_filling",
      f"a balanced sawtooth ending after a clean-up: no forecast, not filling ({row.get('daily')}, {row.get('days_left')}, {row.get('forecast_note')})")

print("--- C) why there is no forecast ---")
clear()
for ago in range(10, 0, -1):
    snapshot(ago, 2 * TB)
snapshot(0, 2 * TB + 800 * GB)
row = card()
check(row["days_left"] is None and row.get("forecast_note") == "freed" and row.get("freed_on") == day(0),
      "only space freed, nothing used: the card says when", f"({row.get('forecast_note')} {row.get('freed_on')})")
first = stats.runs_out_first(90)
check(first is not None and first["days_left"] is None and stats.library_growth(90).get("days_left") is None,
      "the disk counts as measured: Library growth adds no forecast of its own against the card", f"({first})")
accounts.create("boss", "longpassword", is_admin=True)
admin = TestClient(web.app)
admin.post("/login", data={"username": "boss", "password": "longpassword"})
page = admin.get("/library").text
check("Space was freed on" in page and "a forecast once it fills again" in page, "the Disks card says why")
clear()
for ago in range(10, -1, -1):
    snapshot(ago, 2 * TB)
row = card()
check(row["days_left"] is None and row.get("forecast_note") == "not_filling", f"a disk that does not fill says so ({row.get('forecast_note')})")
check("Not filling up" in admin.get("/library").text, "...on the card")
clear()
snapshot(0, 2 * TB)
row = card()
check(row["days_left"] is None and row.get("forecast_note") == "measuring", f"one snapshot: after another day ({row.get('forecast_note')})")
check("A forecast after another day of measuring" in admin.get("/library").text, "...on the card")
past = {r["key"]: r for r in stats.disks_overview(stats.period_between(day(80), day(40)), stats.library_growth,
                                                  stats.disk_growth)["disks"]}["/mnt/a"]
check(past.get("forecast_note") is None, f"a past period before the first snapshot says nothing ({past.get('forecast_note')})")

print()
print(f"DONE - failures: {failures}")
sys.exit(1 if failures else 0)
