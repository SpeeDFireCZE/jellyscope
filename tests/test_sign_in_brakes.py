# -*- coding: utf-8 -*-
"""The names' sign-in brakes after their review (14 Dec 2026, S1-S11).

The owner decided the same day: a name's blocks grow, the administrator unblocks at once, Jellyfin's own lockout is
respected, a local account is never locked out for long. The review of that work found:
S1 two tries at the same moment both read Jellyfin's failures before either was sent - the account got locked.
S2 a flood of other names pushed a name out of the store (its blocks forgotten, even a blocked one).
S3 a stranger chained the short blocks of a local account: one wrong password after each, the administrator never
   got in. A browser that signed in to the name before is trusted now (a device cookie, OWASP) - the name's brake
   does not hold it back; five wrong passwords from it end the trust.
S4 in the demo anybody could lock the public demo account for everybody.
S5 the list in Settings showed whatever anybody typed as a name - a password typed into the name field too.
S6 at Jellyfin's lockout edge: the account's name in the log, a mark on the card, the refused try not counted.
S7 a connection error counted as a wrong password.
S8 names compared like Jellyfin (casefold) and a local account by its own name.
S9 Jellyfin's default limit (0) is 3 for everybody here - the cautious reading.
S10 the list forgets quiet names.
S11 a name with a NUL character was a 500 on PostgreSQL.

Run:
    .venv/bin/python tests/test_sign_in_brakes.py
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
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "sign-in-brakes.db")
os.environ["SECRET_KEY"] = "sign-in-brakes-test-key-0123456789abcdef"
os.environ["JELLYFIN_URL"] = "http://127.0.0.1:1"
os.environ["JELLYFIN_API_KEY"] = "test-key"
os.environ["JELLYSCOPE_DEMO"] = "0"

import httpx  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from _package import substitute  # noqa: E402
from jellyscope import access, accounts, db, demodata, jellyfin, web  # noqa: E402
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
access.login_enabled = lambda: True
login.access.login_enabled = lambda: True
clock = [1_000_000.0]
accounts._name_clock = lambda: clock[0]

# A Jellyfin that keeps count like the real one: a wrong password adds a failure, the limit disables the account,
# a right one forgets them. Its answers take a moment, so tries at the same moment overlap.
USERS: dict[str, dict[str, Any]] = {}
SENT: list[str] = []
DOWN = {"on": False}


def jellyfin_user(name: str, limit: int, failures_so_far: int = 0, admin: bool = False) -> None:
    USERS[name.casefold()] = {"Name": name, "limit": limit, "failures": failures_so_far, "admin": admin,
                              "disabled": False}


class StatefulJellyfin:
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        pass

    async def __aenter__(self) -> "StatefulJellyfin":
        return self

    async def __aexit__(self, *args: Any) -> bool:
        return False

    async def lockout_state(self, name: str, pending: int = 0) -> str:
        await asyncio.sleep(0.05)
        if DOWN["on"]:
            return "unknown"             # like the real one: no list from Jellyfin is "nothing known"
        user = USERS.get(name.strip().casefold())
        if user is None:
            return "unknown"
        return "edge" if user["limit"] > 0 and user["failures"] + pending + 1 >= user["limit"] else "open"

    async def verify_login(self, name: str, password: str) -> dict[str, Any] | None:
        await asyncio.sleep(0.2)
        if DOWN["on"]:
            raise jellyfin.JellyfinError("Could not connect to Jellyfin: {error}", error="down")
        SENT.append(name)
        user = USERS.get(name.strip().casefold())
        if user is None or user["disabled"]:
            return None
        if password != "right-password":
            user["failures"] += 1
            if user["limit"] > 0 and user["failures"] >= user["limit"]:
                user["disabled"] = True
            return None
        user["failures"] = 0
        return {"id": "jf-" + user["Name"], "name": user["Name"], "is_admin": user["admin"], "is_disabled": False}


substitute(web, "JellyfinClient", StatefulJellyfin)


def try_once(name: str, password: str) -> Any:
    """One try at Jellyfin's door; None also when Jellyfin did not answer (login_submit tells the two apart)."""
    try:
        return asyncio.run(login._sign_in_through_jellyfin(name, password))
    except jellyfin.JellyfinError:
        return None


async def at_once(name: str, count: int, password: str = "wrong") -> list[Any]:
    return await asyncio.gather(*(login._sign_in_through_jellyfin(name, password) for _ in range(count)))


def reset() -> None:
    accounts._name_brakes.clear()
    SENT.clear()


print("--- S1 tries at the same moment never lock the account in Jellyfin ---")
for name, limit, so_far in (("Lena", 3, 1), ("Petr", 2, 0), ("Olga", 5, 3)):
    reset()
    jellyfin_user(name, limit, so_far)
    asyncio.run(at_once(name, 2))
    check(not USERS[name.casefold()]["disabled"] and USERS[name.casefold()]["failures"] < limit,
          f"limit {limit}, {so_far} failures before, two at once: not locked ({USERS[name.casefold()]})")

print("--- S6 at the edge: nothing counted here, a mark on the card ---")
reset()
jellyfin_user("Edgar", 3, 2)
for _ in range(4):
    asyncio.run(login._sign_in_through_jellyfin("Edgar", "wrong"))
listed = {entry["name"]: entry for entry in accounts.blocked_names()}
check(not SENT and "Edgar" in listed and listed["Edgar"]["at_limit"] and listed["Edgar"]["blocks"] == 0,
      f"four tries at the edge: none sent, none counted as a block, marked at Jellyfin's limit ({listed.get('Edgar')}, {SENT})")

print("--- S7 a connection error is no wrong password ---")
reset()
jellyfin_user("Conny", -1)
DOWN["on"] = True
for _ in range(5):
    try_once("Conny", "right-password")
DOWN["on"] = False
check(try_once("Conny", "right-password") is not None,
      "five tries while Jellyfin was down, then the right password signs in")

print("--- after the review: a Jellyfin user is known from the synchronised users when Jellyfin gives no list ---")
reset()
with db.connect() as conn:
    conn.execute("INSERT INTO users (id, name, is_administrator, is_disabled, synced_at) VALUES ('jf-ursula', 'Ursula', 0, 0, ?)",
                 (db.utcnow(),))
    conn.commit()
DOWN["on"] = True
real_give_back = accounts.give_back_name_try
accounts.give_back_name_try = lambda door, name: None        # keep the try, to see how it was stored
for _ in range(2):
    try_once("Ursula", "wrong")
accounts.give_back_name_try = real_give_back
DOWN["on"] = False
check(any(e["name"] == "Ursula" for e in accounts.blocked_names()),
      f"a synchronised Jellyfin user is a real account's name even while Jellyfin gives no list ({accounts.blocked_names()})")

print("--- S2 a flood of other names keeps a known name's blocks ---")
reset()
jellyfin_user("Vera", -1)
real_ceiling = accounts.NAMES_COUNTED
accounts.NAMES_COUNTED = 4
asyncio.run(login._sign_in_through_jellyfin("Vera", "wrong"))
asyncio.run(login._sign_in_through_jellyfin("Vera", "wrong"))       # blocked for 15 minutes
clock[0] += 15 * 60 + 1                                            # its block is over: blocks = 1 stays
for n in range(12):
    accounts.take_name_try("jellyfin", f"nobody-{n}", known=False)
vera = next((e for e in accounts.blocked_names() if e["name"] == "Vera"), None)
check(vera is not None and vera["blocks"] == 1, f"Vera keeps her block count through a flood ({vera})")
accounts.NAMES_COUNTED = real_ceiling

print("--- S5 only names of real accounts are listed ---")
reset()
accounts.take_name_try("jellyfin", "my-secret-password", known=False)
accounts.take_name_try("jellyfin", "my-secret-password", known=False)
check(all(e["name"] != "my-secret-password" for e in accounts.blocked_names()) and accounts.unknown_blocked_count() == 1,
      f"text that is no account is only counted ({accounts.blocked_names()}, {accounts.unknown_blocked_count()})")

print("--- S8 names compared like Jellyfin, a local account by its own name ---")
reset()
accounts.take_name_try("jellyfin", "Σοφία")
accounts.take_name_try("jellyfin", "σοφία")                         # the same name in small letters
check(not accounts.take_name_try("jellyfin", "ΣΟΦΊΑ"), "Σοφία, σοφία and ΣΟΦΊΑ are one name")
check(accounts.name_key("jellyfin", "Straße") == accounts.name_key("jellyfin", "STRASSE"), "casefold: ß is ss")

print("--- S9 Jellyfin's default limit (0) counts as 3 for everybody ---")


def users_answer(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json=[{"Name": "Boss", "Policy": {"LoginAttemptsBeforeLockout": 0, "InvalidLoginAttemptCount": 2,
                                                                 "IsAdministrator": True}}])


async def boss_state() -> str:
    async with jellyfin.JellyfinClient("http://jellyfin.test:8096", "k", transport=httpx.MockTransport(users_answer)) as jf:
        return await jf.lockout_state("Boss")


check(asyncio.run(boss_state()) == "edge", "an administrator with 2 failures and the default limit is at the edge")

print("--- S10 the list forgets quiet names ---")
reset()
jellyfin_user("Quiet", -1)
asyncio.run(login._sign_in_through_jellyfin("Quiet", "wrong"))
asyncio.run(login._sign_in_through_jellyfin("Quiet", "wrong"))
clock[0] += accounts.NAME_FORGET_SECONDS + 1
check(all(e["name"] != "Quiet" for e in accounts.blocked_names()), "a week of quiet: gone from the list")

print("--- S3 a trusted browser is not held back by the name's brake ---")
reset()
accounts.create("rescue", "rescue-password", is_admin=True)
admin_browser = TestClient(web.app, client=("192.0.2.10", 50000))
first = admin_browser.post("/login", data={"username": "rescue", "password": "rescue-password"}, follow_redirects=False)
check(first.status_code == 303 and login.DEVICE_COOKIE in admin_browser.cookies, "a sign-in leaves the device cookie")
admin_browser.post("/logout")
for n in range(accounts.LOCAL_WRONG_MAX + 3):                       # a stranger from many addresses
    TestClient(web.app, client=(f"198.51.100.{n + 1}", 50000)).post(
        "/login", data={"username": "rescue", "password": "guess"}, follow_redirects=False)
stranger = TestClient(web.app, client=("198.51.100.200", 50000)).post(
    "/login", data={"username": "rescue", "password": "rescue-password"}, follow_redirects=False)
own = admin_browser.post("/login", data={"username": "rescue", "password": "rescue-password"}, follow_redirects=False)
check(stranger.status_code == 401 and own.status_code == 303,
      f"the name is blocked for a strange browser, the administrator's own browser gets in ({stranger.status_code}, {own.status_code})")
admin_browser.post("/logout")
for _ in range(login.DEVICE_FAILURES):
    admin_browser.post("/login", data={"username": "rescue", "password": "guess"}, follow_redirects=False)
    accounts._attempts.clear()                                     # the address's brake is not what this checks
for n in range(accounts.LOCAL_WRONG_MAX + 3):                       # the stranger again: the name is blocked
    TestClient(web.app, client=(f"198.51.101.{n + 1}", 50000)).post(
        "/login", data={"username": "rescue", "password": "guess"}, follow_redirects=False)
after = admin_browser.post("/login", data={"username": "rescue", "password": "rescue-password"}, follow_redirects=False)
check(after.status_code == 401, f"{login.DEVICE_FAILURES} wrong passwords from the trusted browser end its trust ({after.status_code})")
forged = TestClient(web.app, client=("192.0.2.11", 50000))
forged.cookies.set(login.DEVICE_COOKIE, "not-signed")
check(forged.post("/login", data={"username": "rescue", "password": "rescue-password"},
                  follow_redirects=False).status_code == 401, "a forged device cookie is no trust")

print("--- after the review: only a checked password costs a trusted browser its trust ---")
reset()
jellyfin_user("Trudy", -1)
trudy = TestClient(web.app, client=("192.0.2.30", 50000))
check(trudy.post("/login", data={"username": "Trudy", "password": "right-password"}, follow_redirects=False).status_code == 303,
      "Trudy signs in at the Jellyfin door")
trudy.post("/logout")
DOWN["on"] = True
for _ in range(login.DEVICE_FAILURES + 2):                       # Jellyfin down: nothing is checked
    trudy.post("/login", data={"username": "Trudy", "password": "right-password"}, follow_redirects=False)
    accounts._attempts.clear()
DOWN["on"] = False
for n in range(3):                                              # a stranger blocks the name meanwhile
    TestClient(web.app, client=(f"198.51.102.{n + 1}", 50000)).post(
        "/login", data={"username": "Trudy", "password": "guess"}, follow_redirects=False)
back = trudy.post("/login", data={"username": "Trudy", "password": "right-password"}, follow_redirects=False)
check(back.status_code == 303, f"tries while Jellyfin was down did not end the browser's trust ({back.status_code})")

print("--- S4 the demo's public account has no name's brake ---")
reset()
accounts.create(demodata.DEMO_USERNAME, demodata.DEMO_PASSWORD)
real_demo_mode = login.config.demo_mode
object.__setattr__(login.config, "demo_mode", True)        # a frozen dataclass, shared with the whole app
try:
    for n in range(accounts.LOCAL_WRONG_MAX + 3):
        TestClient(web.app, client=(f"203.0.113.{n + 1}", 50000)).post(
            "/login", data={"username": demodata.DEMO_USERNAME, "password": "vandal"}, follow_redirects=False)
    visitor = TestClient(web.app, client=("203.0.113.200", 50000)).post(
        "/login", data={"username": demodata.DEMO_USERNAME, "password": demodata.DEMO_PASSWORD}, follow_redirects=False)
    check(visitor.status_code == 303, f"vandals cannot lock the public demo account ({visitor.status_code})")
finally:
    object.__setattr__(login.config, "demo_mode", real_demo_mode)

print("--- S11 a NUL in the name is a wrong name, not a 500 ---")
answer = TestClient(web.app, client=("192.0.2.50", 50000), raise_server_exceptions=False).post(
    "/login", data={"username": "res\x00cue", "password": "x"}, follow_redirects=False)
check(answer.status_code == 401, f"401 ({answer.status_code})")

print()
print(f"DONE - failures: {failures}")
sys.exit(1 if failures else 0)
