# -*- coding: utf-8 -*-
"""An account from Jellyfin is called as the person is called in Jellyfin.

The audit of 22 Dec 2026 (A2-10): Petr became petra.novakova in Jellyfin and somebody else became petr. Settings -> Accounts
went on listing the first one as "petr" and the second one as "petr (2)", so rights given to "petr" went to the wrong one.

Run:
    .venv/bin/python tests/test_renamed_viewer.py
"""
from __future__ import annotations

import asyncio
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
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "renamed.db")
os.environ["SECRET_KEY"] = "renamed-viewer-test-key-long-enough-0123"
os.environ["JELLYFIN_URL"] = "http://jellyfin.test"
os.environ["JELLYFIN_API_KEY"] = "test-key"

from _network import refuse_network  # noqa: E402

from jellyscope import access, accounts, db, web_sessions  # noqa: E402
from jellyscope.scanner import sync  # noqa: E402

failures = 0


def check(condition: bool, label: str) -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label}")
    if not condition:
        failures += 1


refuse_network()
db.init_db()
db.set_setting(access.LOGIN_KEY, "1")
accounts.create("boss", "longpassword", is_admin=True)
PETR, NEW = "a" * 32, "b" * 32


def comes_in(jellyfin_id: str, name: str) -> dict[str, Any]:
    return accounts.from_jellyfin({"id": jellyfin_id, "name": name, "is_admin": False, "is_disabled": False})


def named() -> dict[str, str]:
    return {row["jellyfin_user_id"][0]: row["username"] for row in accounts.all_accounts() if row["jellyfin_user_id"]}


class Jellyfin:
    """Only its users."""

    def __init__(self, users: dict[str, str]) -> None:
        self._users = users

    async def users(self) -> list[dict[str, Any]]:
        return [{"Id": jellyfin_id, "Name": name, "Policy": {"IsAdministrator": False, "IsDisabled": False}} for jellyfin_id, name in self._users.items()]


print("--- at the sign-in ---")
first = comes_in(PETR, "petr")
token = web_sessions.create(first["id"])
check(named() == {"a": "petr"}, f"the first sign-in ({named()})")
renamed = comes_in(PETR, "petra.novakova")
check(renamed["username"] == "petra.novakova" and renamed["id"] == first["id"] and accounts.session_fingerprint(renamed) == accounts.session_fingerprint(first),
      f"renamed in Jellyfin: the same account under the new name, its other browsers stay signed in ({named()})")
comes_in(NEW, "petr")
check(named() == {"a": "petra.novakova", "b": "petr"}, f"the next petr is petr ({named()})")

print("--- at the users' sync, without anybody signing in ---")
asyncio.run(sync._sync_users(Jellyfin({PETR: "Petra Černá", NEW: "petr"})))
check(named() == {"a": "Petra Černá", "b": "petr"} and web_sessions.account_of(token)["username"] == "Petra Černá", f"the name follows ({named()})")

print("--- a name that somebody here has already ---")
asyncio.run(sync._sync_users(Jellyfin({PETR: "boss", NEW: "petr"})))
check(named() == {"a": "boss (2)", "b": "petr"} and accounts.get_by_name("boss")["is_admin"], f"a local account keeps its name, the other gets a number ({named()})")
asyncio.run(sync._sync_users(Jellyfin({PETR: "boss", NEW: "petr"})))
check(named() == {"a": "boss (2)", "b": "petr"}, f"...and it does not grow with every sync ({named()})")
asyncio.run(sync._sync_users(Jellyfin({PETR: "petr", NEW: "boss"})))
asyncio.run(sync._sync_users(Jellyfin({PETR: "petr", NEW: "boss"})))
check(named() == {"a": "petr", "b": "boss (2)"}, f"two people who swapped their names ({named()})")
asyncio.run(sync._sync_users(Jellyfin({PETR: "", NEW: "boss"})))
check(named() == {"a": "petr", "b": "boss (2)"}, "an answer without a name changes nothing")

print()
print(f"DONE - failures: {failures}")
sys.exit(1 if failures else 0)
