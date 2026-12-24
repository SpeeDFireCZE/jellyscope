# -*- coding: utf-8 -*-
r"""What is deleted vanishes from the file too - not only from the application's view.

`DELETE` in SQLite only drops a row from the list on the page. Its bytes stay
lying until something overwrites them, so "deleted" history can still be read
from the file. Once that saved data deleted by mistake - and it is at the same
time the reason why "deleted" could not be relied on.

So the application has SQLite overwrite what it deletes, and after the
interventions that delete on purpose the journal goes too and the file gives
its empty room back (`db.compact()`). The test does not ask the application whether the data are
there - it would say "they are not" in both cases. It asks **the file**: it
looks for the viewer's name in its bytes.

Run:
    .venv/bin/python tests/test_deleted_is_gone.py
"""
from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))

_tmp = tempfile.mkdtemp()
FILE = str(Path(_tmp) / "stopa.db")
os.environ["JELLYSCOPE_HOME"] = _tmp
os.environ["DATABASE_PATH"] = FILE
os.environ["SECRET_KEY"] = "testovaci-podpisovy-klic-dostatecne-dlouhy"

from jellyscope import db, purge  # noqa: E402

failures = 0


def check(condition: bool, label: str) -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label}")
    if not condition:
        failures += 1


def traces(mark: str) -> int:
    """How many times the text is in the database files - the WAL journal included."""
    total = 0
    for suffix in ("", "-wal", "-shm"):
        path = Path(FILE + suffix)
        if path.exists():
            total += path.read_bytes().count(mark.encode())
    return total


def fill(user_id: str, mark: str, count: int) -> None:
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO users (id, name, is_administrator, is_disabled,"
            " synced_at) VALUES (?,?,0,0,?)", (user_id, mark, db.utcnow()))
        for index in range(count):
            conn.execute(
                "INSERT INTO playback (session_key, user_id, user_name,"
                " item_id, started_at, last_seen_at, watched_seconds,"
                " is_active) VALUES (?,?,?,?,?,?,?,0)",
                (f"{user_id}-{index}", user_id, mark, f"i-{index}",
                 "2020-01-01 10:00:00", "2020-01-01 10:20:00", 1200))
        conn.commit()


# Debian's and Ubuntu's SQLite overwrites what it deletes by itself (built with SECURE_DELETE), so there the checks below
# held even with the application doing nothing about it. Here every connection starts as SQLite's own default has it
# (Windows, macOS, Alpine): off. What the application does is then its own doing.
real_connect = sqlite3.connect


def connect_as_elsewhere(*args, **kwargs):  # noqa: ANN002, ANN003, ANN201
    conn = real_connect(*args, **kwargs)
    conn.execute("PRAGMA secure_delete = OFF")
    return conn


sqlite3.connect = connect_as_elsewhere
db.init_db()

# An unusual name on purpose - it cannot appear in the file by chance.
MARK = "MirekNeobvykleJmeno"
fill("u-mirek", MARK, 200)

print("--- forgetting a viewer ---")
before = traces(MARK)
check(before > 100, f"before deleting the name is in the file {before}x")

result = purge.forget_user("u-mirek")
check(result["deleted"] == 200, f"200 records were deleted ({result['deleted']})")

after = traces(MARK)
# One trace stays: the name in the `users` table. The account is in Jellyfin,
# it is not deleted from here - see forget_user().
check(after <= 1, f"after forgetting {after} traces remained in the file (the account in users)")
check(db.query_value("SELECT COUNT(*) FROM users WHERE id = ?",
                     ("u-mirek",)) == 1, "and the account stayed in the list")

print()
print("--- the test itself can fail ---")
fill("u-control", "KontrolaNeobvykleJmeno", 200)
plain = sqlite3.connect(FILE)                # a connection that is not the application's
plain.execute("DELETE FROM playback WHERE user_id = 'u-control'")
plain.commit()
plain.execute("PRAGMA wal_checkpoint(TRUNCATE)")
plain.close()
check(traces("KontrolaNeobvykleJmeno") > 100, f"deleted by anybody else the name stays in the file ({traces('KontrolaNeobvykleJmeno')}x)")
with db.connect() as conn:
    check(conn.execute("PRAGMA secure_delete").fetchone()[0] == 1, "the application's connections overwrite what they delete")

print()
print("--- clearing out by age ---")
OLD = "JanaNeobvykleJmeno"
fill("u-jana", OLD, 150)
check(traces(OLD) > 100, "before deleting the name is in the file")

# The records are from 2020, so even the shortest retention clears them out.
cleared = purge.delete_old(purge.MIN_DAYS)
check(cleared["deleted"] == 150, f"150 records were deleted ({cleared['deleted']})")
left = traces(OLD)
check(left <= 1, f"and {left} traces of them remained in the file")

print()
print("--- the file is rewritten only when a good part of it is empty ---")
# With the clean-up on, the rows of one day went every night - and for them the whole database was written anew: a lock on
# everything, twice its size of free room, and on a small server's card gigabytes a week (22 Dec 2026).


def pages() -> tuple[int, int]:
    """The pages of the file, and the empty ones among them."""
    conn = sqlite3.connect(FILE)
    try:
        return tuple(conn.execute(f"PRAGMA {name}").fetchone()[0] for name in ("page_count", "freelist_count"))
    finally:
        conn.close()


fill("u-many", "Many", 6000)
fill("u-few", "MaloNeobvykleJmeno", 300)
before, _ = pages()
purge.forget_user("u-few")
after, empty = pages()
check(after == before and empty > 0 and traces("MaloNeobvykleJmeno") <= 1,
      f"a few rows: the file stays as it is, {empty} of its {after} pages wait for new rows, and there is no trace of them")
purge.forget_user("u-many")
after, empty = pages()
check(after < before / 2 and empty == 0 and traces("Many") <= 1, f"most of the rows: the file gives the room back ({before} -> {after} pages)")

print()
print("--- a reader that keeps the journal: it is not said to be done ---")
# The old pages with the deleted rows lie in the journal (-wal) until it is thrown away, and that waits for readers.
fill("u-read", "CtenarNeobvykleJmeno", 200)
reader = sqlite3.connect(FILE)
reader.execute("BEGIN")
reader.execute("SELECT COUNT(*) FROM playback").fetchone()
sqlite3.connect = lambda *args, **kwargs: connect_as_elsewhere(*args, **{**kwargs, "timeout": 0.2})     # not the usual 15 s
try:
    purge.forget_user("u-read", to_bin=True)
    purge.empty_bin()
    while_reading = purge.finish_deferred_compaction()
    owed = purge.compaction_pending()
finally:
    sqlite3.connect = connect_as_elsewhere
reader.close()
check(while_reading is False and owed != "", f"the debt stays for the next night ({while_reading}, {owed!r})")
check(purge.finish_deferred_compaction() and purge.compaction_pending() == "" and traces("CtenarNeobvykleJmeno") <= 2,
      f"and is paid once nobody reads ({traces('CtenarNeobvykleJmeno')} traces left: the account and the record of the forgetting)")

print()
print("DONE - failures:", failures)
sys.exit(1 if failures else 0)
