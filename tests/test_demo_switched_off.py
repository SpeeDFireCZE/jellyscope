# -*- coding: utf-8 -*-
r"""A demo that is switched off, and one that runs for long (the audit of 22 Dec 2026, A11).

Whoever tried the container as a demo (JELLYSCOPE_DEMO=1) and then switched it off stood before a sign-in page nobody
could pass: the demo's account does not work outside the demo mode, and because it exists, no page offered the first
administrator. And the library, the history and the apps were the made-up ones. Now such a database is put aside.
A public demo has no scheduler that would tidy the sign-in sessions, and anybody signs in as often as they like.

Run:
    .venv/bin/python tests/test_demo_switched_off.py
"""
from __future__ import annotations

import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))

_tmp = Path(tempfile.mkdtemp())
os.environ["JELLYSCOPE_HOME"] = str(_tmp)
os.environ["DATABASE_PATH"] = "data/jellyscope.db"
os.environ["SECRET_KEY"] = "demo-switched-off-key-0123456789abcdef"
DATA = _tmp / "data"
DATABASE = DATA / "jellyscope.db"

failures = 0


def check(condition: bool, label: str) -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label}")
    if not condition:
        failures += 1


def start(demo: bool) -> str:
    """run.py up to the moment the server would start: what it says."""
    code = "import sys, uvicorn; uvicorn.run = lambda *a, **k: None; import run; sys.exit(run.main())"
    environment = {**os.environ, "JELLYSCOPE_DEMO": "1" if demo else "0"}
    found = subprocess.run([sys.executable, "-c", code], cwd=PROJECT, env=environment, capture_output=True, text=True, timeout=180)
    return found.stdout + found.stderr


def count(table: str, path: Path = DATABASE) -> int:
    with sqlite3.connect(path) as conn:
        return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


def demos_database_again() -> None:
    """The database put aside back in its place, without the journal of the one that lies there."""
    for suffix in ("", "-wal", "-shm"):
        DATABASE.with_name(DATABASE.name + suffix).unlink(missing_ok=True)
    shutil.copy(aside[0], DATABASE)


print("--- a demo, then a real installation over the same folder ---")
start(demo=True)
plays = count("playback")
check(plays > 1000 and count("accounts") == 1, f"the demo has its data and its account ({plays} plays)")
said = start(demo=False)
aside = sorted(DATA.glob("jellyscope-demo-*.db"))
check(len(aside) == 1 and count("playback", aside[0]) == plays, f"its database is put aside, whole ({[path.name for path in aside]})")
check(count("accounts") == 0 and count("items") == 0 and count("playback") == 0, "the installation starts empty")
check("put aside" in said and str(aside[0]) in said and "first visit creates the administrator" in said, "the start says so, and the first visit creates the administrator")
said = start(demo=False)
check("put aside" not in said and len(list(DATA.glob("jellyscope-demo-*.db"))) == 1, "the next start has nothing to do")

print("--- somebody took the demo's database for their own ---")
demos_database_again()
with sqlite3.connect(DATABASE) as conn:
    conn.execute("INSERT INTO accounts (username, password_hash, is_admin, created_at) VALUES ('petr', 'x', 1, '2026-12-01 10:00:00')")
said = start(demo=False)
check("put aside" not in said and count("accounts") == 2 and count("playback") == plays, "with another account it is somebody's and stays")

from jellyscope import accounts, demodata, web_sessions  # noqa: E402

demos_database_again()
with sqlite3.connect(DATABASE) as conn:
    conn.execute("UPDATE accounts SET password_hash = ? WHERE username = 'demo'", (accounts.hash_password("a password of my own"),))
said = start(demo=False)
check("put aside" not in said and count("accounts") == 1 and count("playback") == plays,
      "locked out, they gave the account demo a password of their own (manage.py password demo): theirs too")

print("--- the sessions of a public demo ---")

with sqlite3.connect(DATABASE) as conn:
    account = conn.execute("SELECT id FROM accounts WHERE username = 'demo'").fetchone()[0]
    now = "strftime('%Y-%m-%d %H:%M:%S', 'now', '-' || ? || ' seconds')"
    conn.executemany(f"INSERT INTO web_sessions (token_hash, account_id, created_at, last_used_at) VALUES (?, ?, {now}, {now})",
                     [(f"{k:064d}", account, k, k) for k in range(300)])
check(web_sessions.clean_up() == 0 and count("web_sessions") == 300, "sessions in use stay where a scheduler tidies the rest")
check(web_sessions.clean_up(100) == 200 and count("web_sessions") == 100, "the demo keeps no more than its ceiling")
with sqlite3.connect(DATABASE) as conn:
    kept = conn.execute("SELECT MAX(token_hash) FROM web_sessions").fetchone()[0]
check(int(kept) == 99, f"the ones used last ({int(kept)})")
source = (PROJECT / "jellyscope" / "demodata.py").read_text(encoding="utf-8")
loop = source[source.index("async def keep_refreshing"):source.index("# The made-up \"running right now\"")]
check(demodata.MAX_SESSIONS >= 1000 and "web_sessions.clean_up, MAX_SESSIONS" in loop, "the demo's hourly task does it")

shutil.rmtree(_tmp, ignore_errors=True)
print()
print("DONE - failures:", failures)
sys.exit(1 if failures else 0)
