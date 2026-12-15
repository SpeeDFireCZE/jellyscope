# -*- coding: utf-8 -*-
"""The demo never touches a real installation (audit 14 Dec 2026, A9-01, A9-02, A9-05, A9-10, A9-12).

A) `python demo.py` next to a real installation that saved its database choice (data/database.json - every
   PostgreSQL one) took that database: it deleted the history, replaced the Jellyfin connection and left an
   administrator demo/demodemo. The demo now keeps to its own SQLite file.
B) JELLYSCOPE_DEMO=1 on an installation with real data did the same at start ("a read-only mode" in the docs).
   The demo now refuses a database that holds data but was not made by the demo - run.py ends with a message.
C) The account demo/demodemo, whose password is public, does not sign in outside the demo mode.
D) In the demo nobody downloads or sees the backups (they hold the visitors' addresses), and no address is
   blocked for ever (nobody can lift it there). demo.py has no public signing key of its own.

Each case runs in its own process: the configuration is read at import.

Run:
    .venv/bin/python tests/test_demo_guard.py
"""
from __future__ import annotations

import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
PYTHON = sys.executable
failures = 0


def check(condition: bool, label: str, detail: str = "") -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label} {detail if not condition else ''}")
    if not condition:
        failures += 1


def run(code: str, home: Path, **env: str) -> subprocess.CompletedProcess:
    full = {k: v for k, v in os.environ.items() if not k.startswith(("JELLYSCOPE_", "DATABASE_", "SECRET_KEY"))}
    full.update({"JELLYSCOPE_HOME": str(home), "SECRET_KEY": "demo-guard-test-key-long-enough-0123456789",
                 "JELLYFIN_URL": "http://127.0.0.1:1", "JELLYFIN_API_KEY": "x", **env})
    return subprocess.run([PYTHON, "-c", code], cwd=PROJECT, env=full, capture_output=True, text=True, timeout=600)


def real_installation(home: Path, file_name: str) -> Path:
    """A real installation's SQLite database: one title, one play, an administrator - no demo marker."""
    (home / "data").mkdir(parents=True, exist_ok=True)
    database = home / "data" / file_name
    done = run("""
from jellyscope import accounts, db
db.init_db()
with db.connect() as conn:
    conn.execute("INSERT INTO items (id, name, type) VALUES ('real-1', 'My film', 'Movie')")
    conn.execute("INSERT INTO playback (session_key, user_id, item_id, started_at, last_seen_at, watched_seconds) VALUES ('s-real-1', 'u', 'real-1', ?, ?, 60)",
                 (db.utcnow(), db.utcnow()))
    conn.commit()
db.set_setting("jellyfin_url", "http://my-jellyfin:8096")
accounts.create("boss", "longpassword", is_admin=True)
""", home, DATABASE_PATH=str(database))
    assert done.returncode == 0, done.stderr[-2000:]
    return database


def facts(database: Path) -> dict:
    con = sqlite3.connect(f"file:{database}?mode=ro", uri=True)
    try:
        return {"items": [r[0] for r in con.execute("SELECT id FROM items")],
                "plays": con.execute("SELECT COUNT(*) FROM playback").fetchone()[0],
                "jellyfin_url": (con.execute("SELECT value FROM settings WHERE key = 'jellyfin_url'").fetchone() or [None])[0],
                "accounts": sorted(r[0] for r in con.execute("SELECT username FROM accounts"))}
    finally:
        con.close()


print("--- A) demo.py next to an installation with a saved database choice ---")
home = Path(tempfile.mkdtemp())
real = real_installation(home, "real.db")
(home / "data" / "database.json").write_text(json.dumps({"kind": "sqlite", "path": str(real)}), encoding="utf-8")
before = facts(real)
demo = run("""
import runpy, sys
sys.argv = ['demo.py']
import os
namespace = runpy.run_path('demo.py', run_name='not_main')     # its environment, without starting the server
from jellyscope import db, demodata
print('DATABASE', db.database_config().kind, db.database_config().path)
db.init_db()
demodata.prepare(quiet=True)
""", home)
check(demo.returncode == 0, "the demo prepares its data", demo.stderr[-1500:])
check(facts(real) == before, "the real database is untouched (data, connection, no demo account)", f"({facts(real)})")
check("DATABASE sqlite" in demo.stdout and "demo.db" in demo.stdout, f"the demo keeps to its own file ({demo.stdout.strip()[-200:]})")

print("--- B) JELLYSCOPE_DEMO=1 on an installation with real data ---")
home = Path(tempfile.mkdtemp())
real = real_installation(home, "jellyscope.db")
before = facts(real)
refused = run("""
from jellyscope import db, demodata
db.init_db()
try:
    demodata.prepare(quiet=True)
    print('PREPARED')
except demodata.NotADemoDatabase as error:
    print('REFUSED', error)
""", home, DATABASE_PATH=str(real), JELLYSCOPE_DEMO="1")
check("REFUSED" in refused.stdout and facts(real) == before, "prepare() refuses it and changes nothing",
      f"({refused.stdout.strip()[-300:]} {refused.stderr[-500:]})")
# The daily refresh and the wipe delete on their own: safe only because prepare() refused first. They check by
# themselves now (the final review of 14 Dec 2026) - the made-up apps' wipe would take the real *Arr history too.
deleting = run("""
from jellyscope import db, demodata
db.init_db()
for name in ('refresh', 'wipe'):
    try:
        getattr(demodata, name)()
        print('DELETED', name)
    except demodata.NotADemoDatabase:
        print('REFUSED', name)
""", home, DATABASE_PATH=str(real), JELLYSCOPE_DEMO="1")
check("REFUSED refresh" in deleting.stdout and "REFUSED wipe" in deleting.stdout and facts(real) == before,
      "refresh() and wipe() refuse a real installation by themselves", f"({deleting.stdout.strip()[-300:]} {deleting.stderr[-500:]})")
with socket.socket() as probe:
    probe.bind(("127.0.0.1", 0))
    port = str(probe.getsockname()[1])
try:
    started = run("import runpy; runpy.run_path('run.py', run_name='__main__')", home, DATABASE_PATH=str(real),
                  JELLYSCOPE_DEMO="1", HOST="127.0.0.1", PORT=port)
    ended, said = started.returncode != 0, started.stdout + started.stderr
except subprocess.TimeoutExpired:
    ended, said = False, "run.py kept running"
check(ended and "demo" in said.lower() and "empty" in said.lower() and facts(real) == before,
      "run.py ends with a message instead of starting on it", f"({said[-400:]})")

print("--- C) the public demo account outside the demo mode ---")
signed = run("""
from fastapi.testclient import TestClient
from jellyscope import accounts, db, web
db.init_db()
accounts.create('demo', 'demodemo', is_admin=True)
accounts.create('demo2', 'demodemo', is_admin=True)
client = TestClient(web.app)
first = client.post('/login', data={'username': 'demo', 'password': 'demodemo'}, follow_redirects=False)
print('DEMO', accounts.authenticate('demo', 'demodemo') is None)
print('OTHER', accounts.authenticate('demo2', 'demodemo') is not None)
""", Path(tempfile.mkdtemp()))
check("DEMO True" in signed.stdout and "OTHER True" in signed.stdout,
      "demo/demodemo does not sign in outside the demo, another account with that password does",
      f"({signed.stdout.strip()[-300:]} {signed.stderr[-800:]})")

print("--- D) in the demo: backups, blocks, the signing key ---")
inside = run("""
from fastapi.testclient import TestClient
from jellyscope import accounts, db, demodata, tasks, web
db.init_db()
demodata.prepare(quiet=True)
from pathlib import Path
import os
target = Path(os.environ['JELLYSCOPE_HOME']) / 'data' / 'backups'
target.mkdir(parents=True, exist_ok=True)
db.set_setting('backup_path', str(target))
(target / 'jellyscope-20261126-125335-before-conversion.db').write_bytes(b'SQLite format 3\\x00' + b'x' * 100)
client = TestClient(web.app)
client.post('/login', data={'username': 'demo', 'password': 'demodemo'})
print('DOWNLOAD', client.get('/settings/backup/download', params={'name': 'jellyscope-20261126-125335-before-conversion.db'}).status_code)
print('LISTED', 'before-conversion' in client.get('/settings?section=tasks').text)
for _ in range(len(accounts.BLOCK_STEPS) + 2):
    state = accounts._block('203.0.113.7')
    db.query_value("SELECT 1")
    with db.connect() as conn:
        conn.execute("UPDATE login_blocks SET blocked_until = '2000-01-01 00:00:00' WHERE ip = '203.0.113.7'")
        conn.commit()
print('PERMANENT', state['permanent'])
""", Path(tempfile.mkdtemp()), JELLYSCOPE_DEMO="1", DATABASE_PATH="data/demo.db")
check("DOWNLOAD 404" in inside.stdout, "a backup does not download in the demo", f"({inside.stdout.strip()[-300:]} {inside.stderr[-800:]})")
check("LISTED False" in inside.stdout, "and is not listed")
check("PERMANENT False" in inside.stdout, "no block in the demo is for ever (nobody can lift it there)")
source = (PROJECT / "demo.py").read_text(encoding="utf-8")
check('setdefault("SECRET_KEY"' not in source and "ukazkovy-rezim\")" not in source,
      "demo.py signs with the generated key like run.py, not a key that stands in the source")

print()
print(f"DONE - failures: {failures}")
sys.exit(1 if failures else 0)
