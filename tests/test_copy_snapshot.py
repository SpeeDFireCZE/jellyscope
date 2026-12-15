# -*- coding: utf-8 -*-
"""The database copy reads its source at one moment (audit 14 Dec 2026, A3-08).

dbmigrate.copy_all read the source table by table without a transaction, so each table came from another moment:
the collector or a task writing during the copy gave a target where a mark and the sums behind it part ways
(Prowlarr's synchronisation mark against its counted events, a foreign key without its row). The own export takes
one snapshot for exactly this (tests/test_own_export_pg.py); the copy now does too.

Runs on SQLite and, through .superpowers/tools/test_on_pg.py, with PostgreSQL as the source.

Run:
    .venv/bin/python tests/test_copy_snapshot.py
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
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "source.db")
os.environ["SECRET_KEY"] = "copy-snapshot-test-key-0123456789abcdef"
os.environ["JELLYFIN_URL"] = "http://127.0.0.1:1"
os.environ["JELLYFIN_API_KEY"] = "test-key"

from jellyscope import db, dbmigrate, dialect  # noqa: E402

failures = 0


def check(condition: bool, label: str, detail: str = "") -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label} {detail if not condition else ''}")
    if not condition:
        failures += 1


db.init_db()
source = db.database_config()
with db.connect() as conn:
    conn.execute("INSERT INTO libraries (id, name) VALUES ('lib-1', 'Films')")
    conn.execute("INSERT INTO items (id, name, type) VALUES ('item-1', 'Dune', 'Movie')")
    conn.commit()
target = dialect.DatabaseConfig(kind=dialect.SQLITE, path=str(Path(_tmp) / "target.db"))
with db.connect(target) as conn:
    pass
db.init_db(target) if "config" in db.init_db.__code__.co_varnames else None

happened = {"written": False}
real_executemany = db.Connection.executemany


def executemany_with_a_write(self, sql, rows):
    """At the first rows written into the target, another connection writes a setting into the source - a table
    the copy reads only later (settings comes after libraries and items)."""
    if not happened["written"]:
        happened["written"] = True
        with db.connect(source) as other:
            other.execute("INSERT INTO settings (key, value) VALUES ('written_during_copy', 'yes')"
                          " ON CONFLICT (key) DO UPDATE SET value = excluded.value")
            other.commit()
    return real_executemany(self, sql, rows)


db.Connection.executemany = executemany_with_a_write
try:
    result = dbmigrate.copy_all(source, target)
finally:
    db.Connection.executemany = real_executemany
check(result.get("status") == "ok", f"the copy went through ({result.get('status')}, {result.get('error', '')[:200]})")
db.forget_settings()
in_source = db.query_value("SELECT value FROM settings WHERE key = 'written_during_copy'")
with db.connect(target) as conn:
    in_target = conn.execute("SELECT value FROM settings WHERE key = 'written_during_copy'").fetchone()
check(happened["written"] and in_source == "yes", "another connection wrote into the source during the copy")
check(in_target is None, f"the target holds the source of one moment, not the later write ({dict(in_target) if in_target else None})")

print()
print(f"DONE - failures: {failures}")
sys.exit(1 if failures else 0)
