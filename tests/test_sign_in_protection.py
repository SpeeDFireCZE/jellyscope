# -*- coding: utf-8 -*-
"""Sign-in protections found by the audit of 14 Dec 2026 (A1-01, A1-02, A1-03).

A) Every wrong password at the Jellyfin door went to Jellyfin, which disables a user after a few failures when its
   lockout is on - from this page, which may be public while Jellyfin is not. After two wrong answers for one name
   it is refused here without asking Jellyfin, each further block longer (15 min, 1 h, 6 h, 24 h); the password that
   would lock the account in Jellyfin is never sent; a local account's name is braked too, for at most 15 minutes
   (the owner's decisions, 14 Dec 2026). Quick Connect still works.
B) Quick Connect secrets (from anonymous visitors) and fresh API keys shared one store of 1000 values, the oldest
   dropped first: anonymous starts pushed out an administrator's new key. Each kind has its own ceiling now, and a
   full Quick Connect store refuses a new start instead of dropping anything.
C) An account could not end its other sign-ins (a Jellyfin account's fingerprint never changes): My account has
   "Sign out other devices" now (the owner, 14 Dec 2026).

Run:
    .venv/bin/python tests/test_sign_in_protection.py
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
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "sign-in.db")
os.environ["SECRET_KEY"] = "sign-in-protection-test-key-0123456789"
os.environ["JELLYFIN_URL"] = "http://jellyfin.test:8096"
os.environ["JELLYFIN_API_KEY"] = "test-key"

from fastapi.testclient import TestClient  # noqa: E402

from _package import substitute  # noqa: E402
from jellyscope import access, accounts, db, web  # noqa: E402
from jellyscope.web import base, login  # noqa: E402

failures = 0


def check(condition: bool, label: str, detail: str = "") -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label} {detail if not condition else ''}")
    if not condition:
        failures += 1


db.init_db()
db.set_setting("jellyfin_url", "http://jellyfin.test:8096")
db.set_setting("jellyfin_api_key", "test-key")
asked: list[tuple[str, str]] = []


class FakeJellyfin:
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        pass

    async def __aenter__(self) -> "FakeJellyfin":
        return self

    async def __aexit__(self, *args: Any) -> bool:
        return False

    async def verify_login(self, name: str, password: str) -> dict[str, Any] | None:
        asked.append((name, password))
        if password != "right-password":
            return None
        return {"id": "jf-" + name, "name": name, "is_admin": False, "is_disabled": False}

    async def lockout_state(self, name: str, pending: int = 0) -> str:
        return "edge" if name in AT_THE_EDGE else "open"


AT_THE_EDGE: set[str] = set()                # names one more wrong password would lock in Jellyfin
substitute(web, "JellyfinClient", FakeJellyfin)
access.login_enabled = lambda: True
login.access.login_enabled = lambda: True

print("--- A) wrong passwords at the Jellyfin door ---")
clock = [1000.0]
accounts._name_clock = lambda: clock[0]
for n in range(4):
    TestClient(web.app, client=(f"203.0.113.{n + 1}", 50000)).post(
        "/login", data={"username": "JfAdmin", "password": f"guess-{n}"})
check(len(asked) == 2, f"only two wrong passwords for one name reach Jellyfin ({len(asked)}: {asked})")
asked.clear()
TestClient(web.app, client=("203.0.113.9", 50000)).post("/login", data={"username": "jfadmin", "password": "guess-x"})
check(not asked, "the name in other letter case is the same name")
clock[0] += 16 * 60
answer = TestClient(web.app, client=("203.0.113.10", 50000)).post(
    "/login", data={"username": "JfAdmin", "password": "right-password"}, follow_redirects=False)
check(asked == [("JfAdmin", "right-password")] and answer.status_code == 303,
      f"after 15 minutes the name goes to Jellyfin again ({asked}, {answer.status_code})")

print("--- A2) wrong passwords for one name at the same time ---")
# The check came before Jellyfin was asked and the note only after its answer: requests at the same moment all
# passed the check, and seven wrong passwords reached Jellyfin - enough to disable the account there (the final
# review of 14 Dec 2026). Every try is counted before Jellyfin is asked now (accounts.take_name_try).
import asyncio  # noqa: E402


class SlowJellyfin(FakeJellyfin):
    async def verify_login(self, name: str, password: str) -> dict[str, Any] | None:
        await asyncio.sleep(0.2)
        return await super().verify_login(name, password)


substitute(web, "JellyfinClient", SlowJellyfin)
asked.clear()


async def at_once() -> list[Any]:
    return await asyncio.gather(*(login._sign_in_through_jellyfin("Racer", f"guess-{n}") for n in range(7)))


asyncio.run(at_once())
check(len(asked) == 2, f"seven at once: still only two reach Jellyfin ({len(asked)})")
asked.clear()
clock[0] += 16 * 60
asyncio.run(login._sign_in_through_jellyfin("Racer", "right-password"))
asyncio.run(login._sign_in_through_jellyfin("Racer", "guess-after"))
check(len(asked) == 2, f"a right password forgets the name's tries ({asked})")
substitute(web, "JellyfinClient", FakeJellyfin)

print("--- A3) the name's blocks grow; a right password or the administrator ends them ---")
# The owner's idea (14 Dec 2026): Jellyfin forgets wrong passwords only after a right one, so a fixed 15 minutes
# let a patient stranger try two every quarter of an hour. After the first two each further wrong password blocks
# the name longer (15 min, 1 h, 6 h, 24 h); a right password - or Quick Connect - starts it afresh, and the
# administrator can unblock a name at once (Settings -> Blocks).
asked.clear()
clock[0] = 500_000.0


def attempt(name: str, password: str = "wrong") -> None:
    asyncio.run(login._sign_in_through_jellyfin(name, password))


for _ in range(3):
    attempt("Stepper")
first_round = len(asked)
clock[0] += 15 * 60 + 1
attempt("Stepper")
attempt("Stepper")
second_round = len(asked) - first_round
clock[0] += 15 * 60 + 1                                    # the second block lasts an hour
attempt("Stepper")
during_hour = len(asked) - first_round - second_round
clock[0] += 45 * 60
attempt("Stepper")
after_hour = len(asked) - first_round - second_round - during_hour
check((first_round, second_round, during_hour, after_hour) == (2, 1, 0, 1),
      f"two, then one after 15 min, nothing within the hour, one after it ({first_round}, {second_round}, "
      f"{during_hour}, {after_hour})")
listed = {entry["name"]: entry for entry in accounts.blocked_names()}
check("Stepper" in listed and listed["Stepper"]["blocks"] == 3 and 5 * 3600 < listed["Stepper"]["seconds_left"] <= 6 * 3600,
      f"the third block lasts six hours ({listed.get('Stepper')})")

accounts.create("chief", "longpassword", is_admin=True)
chief = TestClient(web.app, client=("203.0.113.200", 50000))
chief.post("/login", data={"username": "chief", "password": "longpassword"})
blocks_page = chief.get("/settings?section=blocks").text
check("Stepper" in blocks_page and "/settings/blocks/unblock-name" in blocks_page,
      "Settings -> Blocks lists the name with an Unblock button")
stepper_key = next(e["key"] for e in accounts.blocked_names() if e["name"] == "Stepper")
chief.post("/settings/blocks/unblock-name", data={"key": stepper_key})
asked.clear()
attempt("Stepper")
attempt("Stepper")
check(len(asked) == 2, f"unblocked by the administrator: the name starts afresh with two tries ({len(asked)})")

asked.clear()
attempt("Typo")
attempt("Typo")
clock[0] += 15 * 60 + 1
attempt("Typo", "right-password")
attempt("Typo")
attempt("Typo")
check(len(asked) == 5, f"a right password after the block: the next mistakes get two tries again ({len(asked)})")

print("--- A4) never the wrong password that would lock the account in Jellyfin ---")
# The owner's decision of 14 Dec 2026: Jellyfin tells its limit and the failures so far (Policy); the try that would
# lock the account is not sent at all - Quick Connect still lets the person in.
AT_THE_EDGE.add("Edge")
asked.clear()
attempt("Edge", "right-password")
check(not asked, f"at the edge nothing goes to Jellyfin, not even a right password ({asked})")
AT_THE_EDGE.clear()

import httpx  # noqa: E402

from jellyscope import jellyfin as jellyfin_module  # noqa: E402

USERS = [
    {"Name": "Off", "Policy": {"LoginAttemptsBeforeLockout": -1, "InvalidLoginAttemptCount": 9, "IsAdministrator": False}},
    {"Name": "Three", "Policy": {"LoginAttemptsBeforeLockout": 3, "InvalidLoginAttemptCount": 2, "IsAdministrator": False}},
    {"Name": "Fresh", "Policy": {"LoginAttemptsBeforeLockout": 3, "InvalidLoginAttemptCount": 1, "IsAdministrator": False}},
    {"Name": "BossDefault", "Policy": {"LoginAttemptsBeforeLockout": 0, "InvalidLoginAttemptCount": 4, "IsAdministrator": True}},
    {"Name": "UserDefault", "Policy": {"LoginAttemptsBeforeLockout": 0, "InvalidLoginAttemptCount": 1, "IsAdministrator": False}},
]


def users_answer(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json=USERS if request.url.path.endswith("/Users") else [])


async def would_lock(name: str) -> str:
    async with jellyfin_module.JellyfinClient("http://jellyfin.test:8096", "k", transport=httpx.MockTransport(users_answer)) as jf:
        return await jf.lockout_state(name)


answers = {name: asyncio.run(would_lock(name)) for name in ("Off", "three", "Fresh", "BossDefault", "UserDefault", "Nobody")}
check(answers == {"Off": "open", "three": "edge", "Fresh": "open", "BossDefault": "edge", "UserDefault": "open",
                  "Nobody": "unknown"},
      f"Jellyfin's own limit: off (-1), its number, the default 3/5 (0), any letter case, an unknown name ({answers})")

print("--- A5) a local account's name: blocks of at most 15 minutes ---")
# The owner's decision of 14 Dec 2026: a name's brake for local accounts too, against guessing from many addresses -
# short, because a local account (the administrator's above all) is the way in when Jellyfin is down.
accounts.create("rescue", "rescue-password", is_admin=True)
clock[0] = 900_000.0


def local_sign_in(password: str, n: int) -> int:
    answer = TestClient(web.app, client=(f"198.51.100.{n}", 50000)).post(
        "/login", data={"username": "rescue", "password": password}, follow_redirects=False)
    return answer.status_code


# From changing addresses - the address's brake (8 a minute) does not see it, the name's does.
first = accounts.LOCAL_WRONG_MAX
wrongs = [local_sign_in("guess", n) for n in range(1, first + 1)]
blocked_right = local_sign_in("rescue-password", 100)
clock[0] += 61
after_minute = local_sign_in("rescue-password", 101)
check(wrongs == [401] * first and blocked_right == 401 and after_minute == 303,
      f"{first} wrong passwords block the name for a minute, even the right one waits ({wrongs}, {blocked_right}, {after_minute})")
for step in range(first + 6):
    local_sign_in("guess", 110 + step)
    clock[0] += 16 * 60 if step >= first else 0
entry = next((e for e in accounts.blocked_names() if e["door"] == "local"), None)
check(entry is not None and entry["seconds_left"] <= 15 * 60, f"never longer than 15 minutes ({entry})")
clock[0] += 16 * 60
check(local_sign_in("rescue-password", 200) == 303, "a quarter of an hour later the administrator is in")

print("--- A6) a megabyte of a name ---")
accounts.take_name_try("jellyfin", "x" * 1_000_000)
longest = max(len(e["name"]) for e in accounts.blocked_names()) if accounts.blocked_names() else 0
kept = max(len(k) for k in accounts._name_brakes)
check(kept <= 80 and longest <= accounts.NAME_SHOWN, f"only a fingerprint and the name's start are kept ({kept}, {longest})")

print("--- A7) the names' store full, a strange /Users, the edge's timing ---")
# The review of the brake (14 Dec 2026): over the ceiling the first name stored went - a stranger sending thousands of
# other names pushed a blocked one out and got its tries back. A name still blocked is kept now.
real_ceiling = accounts.NAMES_COUNTED
accounts.NAMES_COUNTED = 3
accounts._name_brakes.clear()
accounts.take_name_try("jellyfin", "Victim")
accounts.take_name_try("jellyfin", "Victim")                # blocked for 15 minutes
for n in range(6):
    accounts.take_name_try("jellyfin", f"flood-{n}", known=False)
of_nobody = sum(1 for brake in accounts._name_brakes.values() if not brake.known)
check(not accounts.take_name_try("jellyfin", "Victim") and of_nobody <= 3,
      f"a flood of other names does not push a blocked one out, the ceiling holds the names of nobody ({of_nobody})")
accounts.NAMES_COUNTED = real_ceiling
accounts._name_brakes.clear()

for odd in (5, True, {"Name": "x"}):
    def odd_answer(request: httpx.Request, odd: Any = odd) -> httpx.Response:
        return httpx.Response(200, json=odd)

    async def odd_lock() -> Any:
        async with jellyfin_module.JellyfinClient("http://jellyfin.test:8096", "k",
                                                  transport=httpx.MockTransport(odd_answer)) as jf:
            return await jf.lockout_state("x")
    try:
        outcome: Any = asyncio.run(odd_lock())
    except Exception as error:  # noqa: BLE001 - the failure is the finding
        outcome = type(error).__name__
    check(outcome == "unknown", f"/Users answering {odd!r}: nothing known, no error ({outcome})")

# At the edge nothing goes to Jellyfin; the answer still takes the time of a checked password (the hash), or its
# speed would tell that the name exists in Jellyfin.
hashed: list[bool] = []
real_refusal = login._refused_without_asking


async def counted_refusal(password: str) -> None:
    hashed.append(True)
    return await real_refusal(password)


login._refused_without_asking = counted_refusal
AT_THE_EDGE.add("Edgy")
attempt("Edgy", "whatever")
AT_THE_EDGE.clear()
login._refused_without_asking = real_refusal
check(hashed == [True], f"the refusal at the edge takes as long as a checked password ({hashed})")

print("--- B) the store of held secrets ---")
key_handle = base.hold_secret("an-admins-fresh-key", 600, kind="key")
refused = 0
for n in range(base.HELD_SECRETS_MAX + 50):
    try:
        base.hold_secret(f"quick-secret-{n}", 600, kind="quick")
    except base.HeldSecretsFull:
        refused += 1
check(base.peek_secret(key_handle) == "an-admins-fresh-key",
      "a thousand Quick Connect starts do not push out an administrator's fresh key")
check(refused >= 50, f"a full Quick Connect store refuses a new start instead of dropping one ({refused} refused)")
with base._held_lock:
    base._held_secrets.clear()

print("--- C) sign out other devices ---")
accounts.create("eva", "longpassword")
laptop = TestClient(web.app)
phone = TestClient(web.app)
for device in (laptop, phone):
    device.post("/login", data={"username": "eva", "password": "longpassword"})
check(phone.get("/account").status_code == 200, "signed in on two devices")
page = laptop.get("/account").text
check('action="/account/sign-out-others"' in page, "My account offers to sign out the other devices")
laptop.post("/account/sign-out-others")
check(laptop.get("/account", follow_redirects=False).status_code == 200, "this device stays signed in")
check(phone.get("/account", follow_redirects=False).status_code in (302, 303, 307),
      "the other device is signed out")

print()
print(f"DONE - failures: {failures}")
sys.exit(1 if failures else 0)
