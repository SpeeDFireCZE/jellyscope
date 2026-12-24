# -*- coding: utf-8 -*-
r"""A damaged SQLite file: it is said at once, and no good backup is lost by it (the audit of 22 Dec 2026, A3-03, A3-04).

SQLite's backup() copies pages, it does not read them. A database with one bad page (a dying SD card, a power cut) gave a
bad copy without a word, the night was "done" and the rotation deleted the oldest backup - a good one. And a backup cut
off or zeroed on its way was written over a good database, after which the application did not start.

Run:
    .venv/bin/python tests/test_damaged_database.py
"""
from __future__ import annotations

import asyncio
import os
import re
import sqlite3
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))

_tmp = tempfile.mkdtemp()
DB = Path(_tmp) / "damaged.db"
os.environ["JELLYSCOPE_HOME"] = _tmp
os.environ["DATABASE_PATH"] = str(DB)
os.environ["SECRET_KEY"] = "damaged-database-test-key-long-enough"
os.environ["JELLYFIN_URL"] = "http://127.0.0.1:1"
os.environ["JELLYFIN_API_KEY"] = "x"
os.environ["JELLYSCOPE_DEMO"] = "0"
os.environ["UI_LANGUAGE"] = "en"

from jellyscope import conversion, db, scanner, tasks  # noqa: E402

failures = 0


def check(condition: bool, label: str) -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label}")
    if not condition:
        failures += 1


FOLDER = Path(_tmp) / "backups"
MARK = "A-PLAY-IN-THE-MIDDLE"


def fill() -> None:
    with db.connect() as conn:
        for number in range(3000):
            conn.execute("INSERT INTO playback (session_key, user_id, user_name, item_id, item_name, started_at, last_seen_at,"
                         " watched_seconds, paused_seconds, is_active) VALUES (?, 'u1', 'User', ?, ?, ?, ?, 600, 0, 0)",
                         (f"s:{number}", f"i{number}", MARK if number == 1500 else f"Film {number}",
                          "2026-01-01 00:00:00", "2026-01-01 00:10:00"))


def whole(path: Path) -> bool:
    conn = sqlite3.connect(path)
    try:
        return [row[0] for row in conn.execute("PRAGMA quick_check(1)")] == ["ok"]
    except sqlite3.DatabaseError:
        return False
    finally:
        conn.close()


def fresh() -> None:
    """A whole database of 3000 plays, all of it in the file."""
    for suffix in ("", "-wal", "-shm"):
        Path(f"{DB}{suffix}").unlink(missing_ok=True)
    db.forget_settings()
    db.init_db()
    db.set_settings({"backup_path": str(FOLDER), "backup_keep": "2", "ui_language": "en"})
    fill()
    checkpoint()


def checkpoint() -> None:
    conn = sqlite3.connect(DB)
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.close()


def damage(path: Path, mark: str = MARK) -> None:
    """The page that holds `mark` turns into nonsense."""
    at = path.read_bytes().index(mark.encode()) // 4096 * 4096
    with path.open("r+b") as file:
        file.seek(at)
        file.write(b"\xAA" * 4096)


def night(day: int) -> dict[str, Any]:
    """The nightly backup of a day in the past."""
    made = asyncio.run(tasks.backup_database())
    if made["status"] == "ok":
        when = time.time() - 86400 * (30 - day)
        os.utime(made["file"], (when, when))
    return made


def backups() -> dict[str, bool]:
    return {path.name: whole(path) for path in sorted(FOLDER.iterdir())}


print("--- the live database is damaged: the night says so and the good backups stay ---")
fresh()
night(1)
night(2)
good = backups()
check(len(good) == 2 and all(good.values()), f"two good backups ({good})")
damage(DB)
check(db.query_value("SELECT COUNT(*) FROM items") == 0 and not whole(DB), "one bad page; what does not need it still opens")
failed = [night(3), night(4), night(5)]
check(all(r["status"] == "error" for r in failed) and "The database file is damaged" in failed[0]["message"],
      f"each night is a failed one, with the reason ({[r['status'] for r in failed]}, {failed[0].get('message', '')[:90]})")
run = scanner.last_scan("backup") or {}
check(run.get("status") == "error" and "damaged" in str(run.get("message")), f"and it is in the task log ({run.get('status')}, {str(run.get('message'))[:60]})")
check(backups() == good, f"both good backups are there, and nothing else ({backups()})")

print()
print("--- the check needs nothing the backup folder may not have ---")
# A copy is in WAL mode like the database, and opened the usual way it needs shared memory beside it - which a network
# share may refuse. The backup of a whole database would then fail every night because of its own check.
fresh()
beside: list[str] = []
real_damage = tasks._damage


def watched_damage(conn: sqlite3.Connection) -> str:
    conn.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()
    beside.extend(path.name for path in FOLDER.iterdir() if path.name.endswith(("-wal", "-shm", "-journal")))
    return real_damage(conn)


tasks._damage = watched_damage
made = night(3)
tasks._damage = real_damage
check(made["status"] == "ok" and not beside, f"no journal and no shared memory beside the copy ({beside})")
asked: list[str] = []


def stalled(conn: sqlite3.Connection) -> str:
    raise sqlite3.OperationalError("disk I/O error")


tasks._damage = stalled
made = night(3)
tasks._damage = real_damage
check(made["status"] == "error" and "disk I/O error" in made["message"] and "damaged" not in made["message"],
      f"a share that stops answering is no damage ({made.get('message', '')[:90]})")

print()
print("--- a damaged database is what one restores over ---")
name = next(path.name for path in sorted(FOLDER.iterdir(), reverse=True) if whole(path))
damage(DB)
result = tasks.restore_backup(name)
db.forget_settings()
check(result["status"] == "ok" and whole(DB) and db.query_value("SELECT COUNT(*) FROM playback") == 3000,
      f"the good backup is back ({result.get('message', 'ok')[:90]})")
check((FOLDER / str(result.get("safety"))).is_file(), "the state before it is kept, damaged as it was")

print()
print("--- a damaged backup is refused before anything is overwritten ---")
fresh()
made = Path(night(6)["file"])
content = made.read_bytes()
size = len(content)
for label, broken in (("zeros from the middle on (a disk that ran out)", content[:size // 2 // 4096 * 4096] + b"\0" * (size - size // 2 // 4096 * 4096)),
                      ("a bad page", None), ("cut off", content[:size * 6 // 10])):
    made.write_bytes(content if broken is None else broken)
    if broken is None:
        damage(made)
    db.set_setting("a_mark", label)
    result = tasks.restore_backup(made.name)
    db.forget_settings()
    check(result["status"] == "error" and whole(DB) and db.get_setting("a_mark") == label
          and db.query_value("SELECT COUNT(*) FROM playback") == 3000,
          f"{label}: refused, the database is as it was ({result['status']}: {result.get('message', '')[:80]})")
    if broken is None:
        check("The backup is damaged" in result.get("message", ""), "and the reason is the backup, not the database")
made.unlink()

foreign = FOLDER / "jellyscope-20260101-000000.db"
conn = sqlite3.connect(foreign)
conn.execute("CREATE TABLE recipes (name TEXT)")
conn.close()
result = tasks.restore_backup(foreign.name)
check(result["status"] == "error" and "not its backup" in result["message"] and db.query_value("SELECT COUNT(*) FROM playback") == 3000,
      f"a database of another application is refused too ({result.get('message', '')[:80]})")
foreign.unlink()

print()
print("--- a value that does not fit its column is no damage ---")
fresh()
conn = sqlite3.connect(DB)
conn.execute("PRAGMA writable_schema = ON")
declared = conn.execute("SELECT sql FROM sqlite_master WHERE name = 'playback'").fetchone()[0]
conn.execute("UPDATE sqlite_master SET sql = ? WHERE name = 'playback'",
             (re.sub(r"\bseries_name\s+TEXT", "series_name TEXT NOT NULL", declared),))          # every row has NULL there
conn.commit()
conn.close()
conn = sqlite3.connect(DB)
said = [row[0] for row in conn.execute("PRAGMA quick_check(3)")]
conn.close()
made_anyway = night(7)
check(said != ["ok"] and made_anyway["status"] == "ok",
      f"SQLite complains ({said[:1]}), the backup is made all the same ({made_anyway.get('message', 'ok')[:80]})")

print()
print("--- the start says that the file is damaged and what to do ---")


def start() -> str:
    db.forget_settings()
    db._db_config = None
    try:
        db.init_db()
        return "started"
    except db.DatabaseUnavailable as error:
        return error.translated("en")


fresh()
damage(DB, "backup_keep")                    # a page of the settings: every start reads them
text = start()
check("is damaged" in text and "Put a backup in its place" in text and "UID" not in text and "converted" not in text,
      f"a bad page ({text[:160]!r})")
DB.write_bytes(b"this is no database at all " * 400)
text = start()
check("is damaged" in text and "Put a backup in its place" in text, f"no database at all ({text[:160]!r})")

fresh()
with db.connect() as conn:                   # a database of 1.8.x: the conversion comes first, and a backup before it
    conn.execute("DROP VIEW IF EXISTS playback_kos")
    conn.execute("ALTER TABLE api_tokens RENAME COLUMN status TO stav")
checkpoint()
damage(DB)
text = start()
check(conversion.FAILED in text and "is damaged" in text and "Put a backup in its place" in text and "Make room" not in text,
      f"an old one that has to be converted ({text[:260]!r})")

print()
print(f"DONE - failures: {failures}")
sys.exit(1 if failures else 0)
