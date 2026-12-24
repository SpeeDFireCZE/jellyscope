# -*- coding: utf-8 -*-
"""Statistics: findings of the audit of 14 Dec 2026 (A8-02 to A8-06; A8-01 is in test_disk_forecast_freed.py).

A8-02 the "By player" card showed every app as "Viewer ?" for an account with hidden names: every row carried the
      key user_id (None), and the anonymising took a row with that key for a viewer's.
A8-03 a viewer's and a library's most watched titles grouped by name: a movie and a series called "Fargo", or two
      films of one name, were one row.
A8-04 "Flowing right now" read the whole play history on every refresh; the candidates are bounded by start now.
A8-05 a series' seasons and episodes without a number were first on SQLite and last on PostgreSQL.
A8-06 the .NET default date (year 1) from an app's API was stored as '1-01-01 00:00:00', which the statistics could
      not read back; it is no date.

Run:
    .venv/bin/python tests/test_stats_audit_fixes.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))

_tmp = tempfile.mkdtemp()
os.environ["JELLYSCOPE_HOME"] = _tmp
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "stats-audit.db")
os.environ["SECRET_KEY"] = "stats-audit-fixes-test-key-0123456789ab"
os.environ["JELLYFIN_URL"] = "http://127.0.0.1:1"
os.environ["JELLYFIN_API_KEY"] = "test-key"

from jellyscope import access, db, services, stats  # noqa: E402

failures = 0


def check(condition: bool, label: str, detail: str = "") -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label} {detail if not condition else ''}")
    if not condition:
        failures += 1


db.init_db()
NOW = db.utcnow()


def play(key: str, item_id: str, name: str, series: str | None = None, user: str = "u1", client: str = "Jellyfin Web",
         library: str = "lib-v", seconds: int = 3600, bitrate: int | None = None) -> None:
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO playback (session_key, user_id, user_name, item_id, item_name, series_name, item_type, library_id,"
            " client, started_at, last_seen_at, watched_seconds, bitrate) VALUES (?, ?, 'Eva', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (key, user, item_id, name, series, "Episode" if series else "Movie", library, client, NOW, NOW, seconds, bitrate))
        conn.commit()


with db.connect() as conn:
    conn.execute("INSERT INTO users (id, name, is_administrator, is_disabled, synced_at) VALUES ('u1', 'Eva', 0, 0, ?)", (NOW,))
    conn.commit()

print("--- A8-02 the players of an account with hidden names ---")
play("p1", "film-1", "Dune", client="Jellyfin Web", bitrate=8_000_000)
play("p2", "film-2", "Alien", client="Android TV", bitrate=4_000_000)
rows = stats.bandwidth_by(30, "client")
hidden = access.anonymise(rows, "someone-else")            # as for an account with the names of others hidden
labels = sorted(r["label"] for r in hidden)
check(labels == ["Android TV", "Jellyfin Web"], f"the apps keep their names ({labels})")
check(all("user_id" not in r for r in rows), "a player's row is no viewer's row (no user_id key)")

print("--- A8-03 titles of one name ---")
play("t1", "fargo-film", "Fargo", seconds=7200)
play("t2", "fargo-e1", "Pilot", series="Fargo", seconds=3600)
play("t3", "fargo-e2", "Second", series="Fargo", seconds=3600)
top = {(r["label"], r["is_series"], r["plays"]) for r in stats.user_detail("u1", 30)["top_items"] if r["label"] == "Fargo"}
check(top == {("Fargo", False, 1), ("Fargo", True, 2)}, f"the film and the series called Fargo are two rows ({top})")
library_top = [r for r in stats.library_activity("lib-v", 30)["top_items"] if r["label"] == "Fargo"]
check(len(library_top) == 2, f"and in the library's activity too ({len(library_top)})")

print("--- A8-04 'Flowing right now' bounded by start ---")
# The bound has to reach an index: "(started_at >= ? OR is_active = 1)" still scanned the whole table on SQLite (the
# final review of 14 Dec 2026). The plan of the query the card really runs is read.
asked: list[tuple[str, tuple]] = []
real_query_all = db.query_all


def recording(sql: str, params: tuple = ()) -> list:
    asked.append((sql, tuple(params)))
    return real_query_all(sql, params)


db.query_all = recording
try:
    stats.bandwidth_live(1)
finally:
    db.query_all = real_query_all
live_sql = next((sql, params) for sql, params in asked if "FROM playback" in sql)
if db.database_config().is_postgres:
    print("(the plan is SQLite's EXPLAIN QUERY PLAN - on PostgreSQL the query only has to run)")
    check(bool(asked), "the live flows' query runs")
else:
    with db.connect() as conn:
        plan = [" ".join(str(v) for v in dict(row).values())
                for row in conn.execute("EXPLAIN QUERY PLAN " + live_sql[0], live_sql[1]).fetchall()]
    scans = [line for line in plan if "SCAN playback" in line]
    check(not scans and any("SEARCH playback" in line for line in plan),
          "the live flows' query searches playback through an index, never scans it", f"({plan})")

print("--- A8-05 seasons and episodes without a number ---")
library_source = (PROJECT / "jellyscope" / "stats" / "library_page.py").read_text(encoding="utf-8")
check("ORDER BY i.parent_index_number IS NULL, i.parent_index_number, i.index_number IS NULL, i.index_number" in library_source,
      "the series detail puts those without a number last on both databases")

print("--- A8-06 the .NET default date ---")
for raw in ("0001-01-01T00:00:00Z", "0001-01-01T00:00:00", "0999-12-31T00:00:00Z"):
    check(services.utc_time(raw) is None, f"{raw} is no date", f"({services.utc_time(raw)})")
check(services.utc_time("2026-12-14T10:00:00Z") == "2026-12-14 10:00:00", "a real date still converts")

print()
print(f"DONE - failures: {failures}")
sys.exit(1 if failures else 0)
