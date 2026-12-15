# -*- coding: utf-8 -*-
"""A Jellyfin viewer at the edges the audit of 14 Dec 2026 found (A1-04, A1-05, A1-06).

A) A Jellyfin user who signs in before the users sync (newly added, or the quick refresh off) landed on a 404
   "User not found" - their own page reads the users table, which only the sync writes.
B) A user enabled again in Jellyfin signed in and was signed out at the very next request, until the next sync:
   the table still said disabled.
C) "Viewer N" (hidden names) came from the order of the users' random ids, so a new user moved everybody after
   them. A viewer keeps the number given once now; a new one gets the next.

Run:
    .venv/bin/python tests/test_jellyfin_viewer_edges.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path
from typing import Any

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))
sys.path.insert(0, str(PROJECT / "tests"))

_tmp = tempfile.mkdtemp()
os.environ["JELLYSCOPE_HOME"] = _tmp
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "viewer-edges.db")
os.environ["SECRET_KEY"] = "viewer-edges-test-key-0123456789abcdef"
os.environ["JELLYFIN_URL"] = "http://jellyfin.test:8096"
os.environ["JELLYFIN_API_KEY"] = "test-key"

from fastapi.testclient import TestClient  # noqa: E402

from _package import substitute  # noqa: E402
from jellyscope import access, accounts, db, web  # noqa: E402
from jellyscope.web import login  # noqa: E402

failures = 0


def check(condition: bool, label: str, detail: str = "") -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label} {detail if not condition else ''}")
    if not condition:
        failures += 1


db.init_db()
db.set_setting("jellyfin_url", "http://jellyfin.test:8096")
db.set_setting("jellyfin_api_key", "test-key")
accounts.create("boss", "longpassword", is_admin=True)


class FakeJellyfin:
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        pass

    async def __aenter__(self) -> "FakeJellyfin":
        return self

    async def __aexit__(self, *args: Any) -> bool:
        return False

    async def verify_login(self, name: str, password: str) -> dict[str, Any] | None:
        return {"id": {"nova": "aaaa1111-2222-3333-4444-555566667777", "vratena": "bbbb1111222233334444555566667777"}[name],
                "name": name, "is_admin": False, "is_disabled": False, "image": ""}

    async def lockout_state(self, name: str, pending: int = 0) -> str:
        return "open"


substitute(web, "JellyfinClient", FakeJellyfin)
login.access.login_enabled = lambda: True

print("--- A) signed in before the users sync ---")
newcomer = TestClient(web.app)
answer = newcomer.post("/login", data={"username": "nova", "password": "her-password"})
check(answer.status_code == 200 and "User not found" not in answer.text,
      f"the first page is her own statistics, not a 404 ({answer.status_code}, {answer.url})")

print("--- B) enabled again in Jellyfin ---")
with db.connect() as conn:
    conn.execute("INSERT INTO users (id, name, is_administrator, is_disabled, synced_at)"
                 " VALUES ('bbbb1111222233334444555566667777', 'vratena', 0, 1, ?)", (db.utcnow(),))
    conn.commit()
returned = TestClient(web.app)
returned.post("/login", data={"username": "vratena", "password": "her-password"})
again = returned.get("/account", follow_redirects=False)
check(again.status_code == 200, f"she stays signed in - the sign-in said enabled ({again.status_code})")
check(db.query_value("SELECT is_disabled FROM users WHERE id = 'bbbb1111222233334444555566667777'") == 0,
      "and the users table says so too")

print("--- C) the numbers of hidden viewers ---")
with db.connect() as conn:
    for user_id, name in (("cccc", "Cyril"), ("eeee", "Ema")):
        conn.execute("INSERT INTO users (id, name, is_administrator, is_disabled, synced_at) VALUES (?, ?, 0, 0, ?)",
                     (user_id, name, db.utcnow()))
    access.number_new_viewers(conn)
    conn.commit()
before = {uid: access.nickname(uid) for uid in ("cccc", "eeee")}
with db.connect() as conn:
    conn.execute("INSERT INTO users (id, name, is_administrator, is_disabled, synced_at) VALUES ('0000', 'Adam', 0, 0, ?)",
                 (db.utcnow(),))
    access.number_new_viewers(conn)
    conn.commit()
after = {uid: access.nickname(uid) for uid in ("cccc", "eeee")}
check(before == after, f"a new viewer whose id sorts first does not move the others ({before} -> {after})")
check(access.nickname("0000") not in before.values(), f"the new one gets a number of their own ({access.nickname('0000')})")
check("number_new_viewers" in (PROJECT / "jellyscope" / "scanner" / "sync.py").read_text(encoding="utf-8"),
      "the users sync numbers the new viewers")

print()
print(f"DONE - failures: {failures}")
sys.exit(1 if failures else 0)
