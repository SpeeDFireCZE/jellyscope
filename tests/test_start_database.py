# -*- coding: utf-8 -*-
r"""A start that cannot get at its database says why, and one stopped half-way goes on the next time (the audit of
22 Dec 2026, A3-19, 20, 21).

* Another process writing into the SQLite file for a moment (manage.py, a tool, the previous process) is no reason to
  change the owner of the folder: the outage page says what it is and tries again by itself.
* data/ the application may not enter (700 since 1.9.2, the service of another user): the outage page, not a traceback -
  and never a new empty database with /setup open to the first visitor.
* The very first start stopped between two statements (a full disk, a kill) left a bin without a column, and no later
  start got past it.

Run:
    .venv/bin/python tests/test_start_database.py
"""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))

_tmp = tempfile.mkdtemp()
HOME = Path(_tmp)
DB = HOME / "data" / "start.db"
os.environ["JELLYSCOPE_HOME"] = _tmp
os.environ["DATABASE_PATH"] = str(DB)
os.environ["SECRET_KEY"] = "start-database-test-key-long-enough"
os.environ["JELLYFIN_URL"] = "http://127.0.0.1:1"
os.environ["JELLYFIN_API_KEY"] = "x"
os.environ["JELLYSCOPE_DEMO"] = "0"

from jellyscope import db, dialect  # noqa: E402

failures = 0


def check(condition: bool, label: str) -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label}")
    if not condition:
        failures += 1


print("--- a first start stopped at any statement about the bin: the next one goes on ---")


class Stop(BaseException):
    """The process ends here."""


real_execute = db.Connection.execute
seen: list[str] = []
stop_at = [0]


def execute(self, sql, params=()):  # noqa: ANN001, ANN201
    if db.PLAYBACK_BIN in sql or "playback_kos" in sql:
        seen.append(" ".join(sql.split())[:60])
        if len(seen) == stop_at[0]:
            raise Stop()
    return real_execute(self, sql, params)


def start() -> str:
    db.forget_settings()
    db._db_config = None
    try:
        db.init_db()
        return "started"
    except Stop:
        return "stopped"
    except db.DatabaseUnavailable as error:
        return str(error)


def wipe() -> None:
    for suffix in ("", "-wal", "-shm"):
        Path(f"{DB}{suffix}").unlink(missing_ok=True)


db.Connection.execute = execute
start()
statements, stuck = len(seen), {}
for at in range(1, statements + 1):
    wipe()
    seen.clear()
    stop_at[0] = at
    first = start()
    where, stop_at[0] = seen[-1], 0
    second = start()
    if first != "stopped" or second != "started":
        stuck[where] = second.splitlines()[0]
db.Connection.execute = real_execute
check(statements >= 3 and not stuck, f"stopped before each of its {statements} statements, the start after it goes through ({stuck})")
with db.connect() as conn:
    shape = conn.table_columns(db.PLAYBACK_BIN)
    plays = conn.table_columns("playback")
check(set(shape) == set(plays) | {"event_id"}, "and the bin has the shape of the plays")

print()
print("--- another process is writing: the page says so and tries again ---")
holder = sqlite3.connect(DB, isolation_level=None)
holder.execute("BEGIN IMMEDIATE")
real_connect = sqlite3.connect
sqlite3.connect = lambda *args, **kwargs: real_connect(*args, **{**kwargs, "timeout": 0.1})     # 15 s would be waited out
try:
    db.init_db()
    error = None
except db.DatabaseUnavailable as outage:
    error = outage
finally:
    sqlite3.connect = real_connect
holder.execute("ROLLBACK")
holder.close()
text = str(error)
check(error is not None and error.retry and "database is locked" in text and "UID" not in text and "chown" not in text,
      f"tried again by itself, without advice about owners (retry {getattr(error, 'retry', None)}, {text[:160]!r})")
check(start() == "started", "a moment later it starts")

print()
print("--- a data folder that may not be entered ---")
if hasattr(os, "geteuid") and os.geteuid() != 0:
    (HOME / "data" / "database.json").write_text(json.dumps({"kind": "postgres", "host": "nas", "database": "jellyscope", "user": "js"}), encoding="utf-8")
    elsewhere = str(HOME / "elsewhere.db")
    real_exists = Path.exists

    def ask() -> str:
        try:
            return dialect.load_config(HOME, elsewhere).kind
        except dialect.UnreadableConfig:
            return "refused"
        except OSError as problem:
            return type(problem).__name__

    (HOME / "data").chmod(0)
    try:
        today = ask()
        Path.exists = lambda self, **k: os.path.exists(self)      # Python 3.14: "may not be entered" is "not there"  # type: ignore[method-assign]
        tomorrow = ask()
        Path.exists = real_exists                                  # type: ignore[method-assign]
        ran = subprocess.run([sys.executable, str(PROJECT / "manage.py"), "accounts"], capture_output=True, text=True, timeout=60,
                             env={**os.environ, "DATABASE_PATH": str(DB)}, check=False)
    finally:
        Path.exists = real_exists                                  # type: ignore[method-assign]
        (HOME / "data").chmod(0o700)
    check(today == tomorrow == "refused", f"never taken for a new installation on SQLite, whatever the Python ({today}, {tomorrow})")
    check(ran.returncode == 1 and "Traceback" not in ran.stderr and "Permission denied" in ran.stderr,
          f"manage.py says it in a sentence ({ran.returncode}, {ran.stderr.strip()[:140]!r})")
    (HOME / "data" / "database.json").unlink()
check(dialect.load_config(HOME, "x.db").kind == dialect.SQLITE, "no database.json at all still means SQLite")

print()
print(f"DONE - failures: {failures}")
sys.exit(1 if failures else 0)
