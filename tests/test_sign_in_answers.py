# -*- coding: utf-8 -*-
"""What a refused sign-in costs, says and how long it takes.

The audit of 22 Dec 2026:
* A2-04 - while Jellyfin was down, a right password was counted against the address as a wrong one. The eighth try was a
  block of a minute, then 2, 5, 15 and for good - for the household, behind some proxies for everybody, and for the local
  administrator with the right password, the account that exists for exactly this moment.
* A2-12 - "Sign in with a code" then blamed the settings: "Quick Connect is switched off on the Jellyfin server".
* A2-15 - the time of a refusal told which names have a local account: the hash took 118-231 ms, Jellyfin's answer 60.

Run:
    .venv/bin/python tests/test_sign_in_answers.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))
sys.path.insert(0, str(PROJECT / "tests"))

_tmp = tempfile.mkdtemp()
os.environ["JELLYSCOPE_HOME"] = _tmp
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "answers.db")
os.environ["SECRET_KEY"] = "sign-in-answers-test-key-long-enough-012"
os.environ["JELLYFIN_URL"] = "http://jellyfin.test"
os.environ["JELLYFIN_API_KEY"] = "test-key"

import httpx  # noqa: E402
from _network import refuse_network  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from jellyscope import access, accounts, collector, db, jellyfin, web  # noqa: E402
from jellyscope.web import login  # noqa: E402

failures = 0


def check(condition: bool, label: str) -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label}")
    if not condition:
        failures += 1


refuse_network()
db.init_db()
db.set_settings({access.LOGIN_KEY: "1", "ui_language": "en"})
accounts.create("boss", "longpassword", is_admin=True)
JELLYFIN = {"state": "up"}


def answer(request: httpx.Request) -> httpx.Response:
    if JELLYFIN["state"] == "down":
        raise httpx.ConnectError("refused", request=request)
    if JELLYFIN["state"] == "starting":
        return httpx.Response(503, text="Jellyfin is starting")
    if request.url.path == "/Users/AuthenticateByName":
        body = json.loads(request.content)
        if (body["Username"], body["Pw"]) == ("petr", "right-password"):
            return httpx.Response(200, json={"AccessToken": "t", "User": {"Id": "u-petr", "Name": "petr", "Policy": {}}})
        return httpx.Response(401, json={})
    if request.url.path == "/QuickConnect/Enabled":
        return httpx.Response(200, text="true" if JELLYFIN["state"] == "up" else "false")
    if request.url.path == "/QuickConnect/Initiate":
        return httpx.Response(200, json={"Secret": "s", "Code": "123456"})
    return httpx.Response(200, json=[])


async def entered(self: jellyfin.JellyfinClient) -> jellyfin.JellyfinClient:
    self._client = httpx.AsyncClient(transport=httpx.MockTransport(answer), base_url="http://jellyfin.test")
    return self


jellyfin.JellyfinClient.__aenter__ = entered                             # type: ignore[method-assign]
login.REFUSED_AFTER = 0.0
WRONG, DOWN = "Wrong username or password.", "Jellyfin does not answer right now"


def sign_in(name: str, password: str) -> httpx.Response:
    return TestClient(web.app).post("/login", data={"username": name, "password": password}, follow_redirects=False)


def fresh() -> None:
    accounts._attempts.clear()
    accounts._name_brakes.clear()
    with db.connect() as conn:
        conn.execute("DELETE FROM login_blocks")
        conn.commit()


print("--- Jellyfin is down: nobody checked the password, so it is no wrong one ---")
for state in ("down", "starting"):
    fresh()
    JELLYFIN["state"] = state
    codes = [sign_in("petr", "right-password").status_code for _ in range(12)]
    check(set(codes) == {401} and not accounts.list_blocks(), f"{state}: twelve right passwords block nobody ({codes})")
    check(sign_in("boss", "longpassword").status_code == 303, f"{state}: the local administrator gets in")
    codes = [TestClient(web.app).post("/login/quick").status_code for _ in range(12)]
    page = TestClient(web.app).post("/login/quick").text
    check(set(codes) == {400} and "Jellyfin did not answer" in page and "switched off" not in page,
          f"{state}: twelve starts of a code block nobody and say what is wrong ({codes})")
    JELLYFIN["state"] = "up"
    check(sign_in("petr", "right-password").status_code == 303, f"{state}: once Jellyfin is back, the right password signs in")

print("--- the wrong ones still count, those from before the outage too ---")
fresh()
codes = [sign_in("boss", "wrong").status_code for _ in range(6)]
JELLYFIN["state"] = "down"
codes += [sign_in("petr", "right-password").status_code for _ in range(5)]
JELLYFIN["state"] = "up"
codes += [sign_in("boss", "wrong").status_code for _ in range(2)]
check(codes == [401] * 12 + [429], f"six wrong, an outage, two wrong: the eighth wrong one blocks ({codes})")
check(sign_in("boss", "longpassword").status_code == 429, "...and the block holds for a right password")
fresh()
JELLYFIN["state"] = "off"                      # it answers: Quick Connect is switched off
page = TestClient(web.app).post("/login/quick").text
check("Quick Connect is switched off" in page, "Quick Connect that is really off is said")
JELLYFIN["state"] = "up"

print("--- what the refusal says does not depend on the name ---")
# By the collector, not by this very request: said only at Jellyfin's door, it would tell which names are local.
for status, expected in (("ok", False), ("error", True)):
    db.set_setting(collector.STATUS_KEY, status)
    for state in ("up", "down"):
        JELLYFIN["state"] = state
        fresh()
        texts = {name: sign_in(name, "wrong").text for name in ("boss", "petr", "nobody")}
        check(all(WRONG in text and (DOWN in text) == expected for text in texts.values()),
              f"the collector says {status}, Jellyfin is {state}: the same words for a local name, Jellyfin's and nobody's "
              f"({ {name: DOWN in text for name, text in texts.items()} })")
db.set_setting(access.LOGIN_KEY, "0")
check(DOWN not in sign_in("boss", "wrong").text, "without sign-in through Jellyfin nothing is said about it")
db.set_settings({access.LOGIN_KEY: "1", collector.STATUS_KEY: "ok"})
JELLYFIN["state"] = "up"

print("--- how long it takes does not depend on the name ---")
login.REFUSED_AFTER = 0.6


def took(name: str, password: str) -> float:
    began = time.monotonic()
    response = sign_in(name, password)
    assert response.status_code == 401, response.status_code
    return time.monotonic() - began


fresh()
accounts.hash_password("warm-up")
times = {"a local name": took("boss", "wrong"), "Jellyfin's": took("petr", "wrong"), "nobody's": took("nobody", "wrong"), "an empty password": took("petr", "")}
for _ in range(2):
    accounts.take_name_try("jellyfin", "petr")
times["a blocked name"] = took("petr", "wrong")
JELLYFIN["state"] = "down"
times["Jellyfin down"] = took("nobody", "wrong")
JELLYFIN["state"] = "up"
db.set_setting(access.LOGIN_KEY, "0")
times["sign-in through Jellyfin off"] = took("petr", "wrong")
db.set_setting(access.LOGIN_KEY, "1")
floor = login._refusal_takes()
check(all(value >= 0.6 for value in times.values()) and max(times.values()) - min(times.values()) < 0.6,
      f"every refusal takes the same: at least {floor:.2f} s ({ {k: round(v, 2) for k, v in times.items()} })")
began = time.monotonic()
check(sign_in("boss", "longpassword").status_code == 303 and time.monotonic() - began < 0.6 + accounts.hash_seconds(), "a right password does not wait")
real_seconds = accounts.hash_seconds
accounts.hash_seconds = lambda: 1.6                                      # type: ignore[assignment]
slow = login._refusal_takes()
accounts.hash_seconds = lambda: 60.0                                     # type: ignore[assignment]
stuck = login._refusal_takes()
accounts.hash_seconds = real_seconds                                     # type: ignore[assignment]
check(slow == 2.0 and stuck == 5.0, f"on a computer where the hash takes 1.6 s a refusal takes 2 s, never over 5 ({slow}, {stuck})")

print()
print(f"DONE - failures: {failures}")
sys.exit(1 if failures else 0)
