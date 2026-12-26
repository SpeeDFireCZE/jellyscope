# -*- coding: utf-8 -*-
r"""A sign-in ends some days after it began, however often the person comes (the owner's decision of 25 Dec 2026).

It used to end only when nobody used it for 14 days (tests/test_web_sessions.py), so a stolen one lasted for ever. Now it
has a limit from the moment of signing in: 30 days, unless the administrator sets another number or switches it off in
Settings → Accounts.

A) the limit of 30 days: also for somebody who comes every day, for every copy of the cookie;
B) switched off a sign-in lasts while it is used, 14 days without a visit still end it;
C) the administrator's number holds at once, for those signed in already too, and what it ended stays ended; nonsense keeps
   the saved one; nobody else sets it;
D) only proving who one is begins the days again: a password does, signing out other devices does not - nor two such
   requests at once, which gave a stolen sign-in new days (the review of 25 Dec 2026);
E) the sign-in page says that the sign-in has expired, and that what was sent is not saved; My account until when it lasts;
F) accounts the administrator leaves out (a service account, a screen on a wall): only 14 days without a visit end their
   sign-ins, everybody else keeps the limit.

Run:
    .venv/bin/python tests/test_sign_in_limit.py
    .venv/bin/python .superpowers/tools/test_on_pg.py tests/test_sign_in_limit.py
"""
from __future__ import annotations

import logging
import os
import re
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))
sys.path.insert(0, str(PROJECT / "tests"))

_tmp = tempfile.mkdtemp()
os.environ["JELLYSCOPE_HOME"] = _tmp
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "sign-in-limit.db")
os.environ["SECRET_KEY"] = "sign-in-limit-test-key-long-enough-0123"
os.environ["JELLYFIN_URL"] = "http://127.0.0.1:1"
os.environ["JELLYFIN_API_KEY"] = "test-key"
os.environ["JELLYSCOPE_DEMO"] = "0"

from fastapi import Request  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from _apps import login  # noqa: E402
from jellyscope import accounts, db, formatting, web, web_sessions  # noqa: E402
from jellyscope.web import base as web_base  # noqa: E402

failures = 0
db.init_db()
db.set_settings({"ui_language": "en", "app_timezone": "Europe/Prague"})
ADMIN, READER = accounts.create("admin", "longpassword", is_admin=True), accounts.create("reader", "readerpass")
SCREEN = accounts.create("screen", "screenpassword")
COOKIE = "jellyscope_session"


def check(condition: bool, label: str, detail: Any = "") -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label}{'' if condition else f' ({detail})'}")
    if not condition:
        failures += 1


def ago(days: float) -> str:
    return (datetime.now(UTC) - timedelta(days=days)).strftime(db.TIME_FORMAT)


def signed_in(days: float, name: str = "reader", password: str = "readerpass", unused: float = 0) -> TestClient:
    """A browser signed in `days` ago and used `unused` days ago for the last time - the account's only one."""
    account = {"reader": READER, "admin": ADMIN, "screen": SCREEN}[name]
    web_sessions.end_all(account)
    client = login(name, password)
    with db.connect() as conn:
        conn.execute("UPDATE web_sessions SET created_at = ?, last_used_at = ? WHERE account_id = ?", (ago(days), ago(unused), account))
    return client


def opens(client: TestClient) -> bool:
    return client.get("/account", follow_redirects=False).status_code == 200


def records(account: int = READER) -> list[dict[str, Any]]:
    return [dict(r) for r in db.query_all("SELECT * FROM web_sessions WHERE account_id = ? ORDER BY created_at", (account,))]


def copy_of(client: TestClient) -> TestClient:
    """Another browser with the same cookie, as if this server had sent it."""
    other = TestClient(web.app)
    other.cookies.set(COOKIE, client.cookies.get(COOKIE) or "", domain="testserver.local")
    return other


def meanwhile(path: str, client: TestClient, what: Any) -> Any:
    """The client's POST to `path`, with `what()` happening after the guard let it in and before the route runs."""
    done = []

    def guard(request: Request) -> dict[str, Any]:
        account = web_base.require_login(request)
        if request.url.path == path and not done:
            done.append(True)
            what()
        return account

    web.app.dependency_overrides[web_base.require_login] = guard
    try:
        return client.post(path, follow_redirects=False)
    finally:
        web.app.dependency_overrides.clear()


def limit(client: TestClient, **fields: Any) -> Any:
    answer = client.post("/settings/accounts/sign-in-limit", data=fields, follow_redirects=False)
    db.forget_settings()
    return answer


print("--- A) thirty days, whoever comes every day too ---")
check(web_sessions.limit_setting() == (True, 30), "on for everybody, 30 days", web_sessions.limit_setting())
check(opens(signed_in(29.9)), "signed in less than 30 days ago: open")
client = signed_in(30.1)
copy = copy_of(client)
check(not opens(client) and not opens(copy), "signed in more than 30 days ago and used a moment ago: over, in every copy of the cookie")
check(records() == [], "and its record is gone", records())
daily = signed_in(0)
for day in range(1, 40):
    with db.connect() as conn:
        conn.execute("UPDATE web_sessions SET created_at = ?, last_used_at = ? WHERE account_id = ?", (ago(day - 0.01), ago(1), READER))
    if not opens(daily):
        break
check(day == 31, "somebody who comes every day is let in for 30 days, then signs in again", day)

print("--- B) switched off ---")
db.set_setting(web_sessions.LIMIT_ENABLED, "0")
check(web_sessions.limit_days() == 0 and opens(signed_in(500)), "a sign-in lasts while it is used")
check(web_sessions.LIFETIME_SECONDS == 14 * 86400 and not opens(signed_in(500, unused=15)), "14 days without a visit still end it, as the page says")
db.set_setting(web_sessions.LIMIT_ENABLED, "1")

print("--- C) the administrator sets it ---")
admin = signed_in(0, "admin", "longpassword")
page = admin.get("/settings?section=accounts").text
card = page[page.index('id="sign-in-limit"'):] if 'id="sign-in-limit"' in page else ""
number = re.search(r'<input[^>]*name="session_limit_days"[^>]*>', card)
check("checked" in (re.search(r'<input[^>]*name="session_limit_enabled"[^>]*>', card) or [""])[0]
      and number is not None and all(part in number.group() for part in ('value="30"', 'min="1"', 'max="365"')),
      "Settings → Accounts shows it on, with its days and their range", card[:400])
note = re.search(r'<div class="flash info"[^>]*>(.*?)</div>', card, flags=re.S)
check(note is not None and f"After {web_sessions.LIFETIME_SECONDS // 86400} days without a visit" in note.group(1) and "even when more days are set here" in note.group(1),
      "a box of its own says that 14 days without a visit end a sign-in before the 30 set here", card[:900])
week_old, day_old = signed_in(8), login("reader", "readerpass")
answer = limit(admin, session_limit_enabled="on", session_limit_days="7")
check(answer.status_code == 303 and answer.headers["location"] == "/settings?section=accounts#sign-in-limit" and web_sessions.limit_days() == 7,
      "seven days are saved", [answer.status_code, web_sessions.limit_setting()])
check(not opens(week_old) and opens(day_old), "and hold at once: who signed in eight days ago is out, who signed in today stays")
limit(admin, session_limit_enabled="on", session_limit_days="30")
check(not opens(week_old), "who was put out by the seven days stays out when there are thirty again")
absent = signed_in(20)
for back in ({"session_limit_enabled": "on", "session_limit_days": "30"}, {"session_limit_days": "7"}):
    limit(admin, session_limit_enabled="on", session_limit_days="7")
    gone = records() == []
    limit(admin, **back)
    check(gone and not opens(absent), "also who did not come in between: a number raised again or a limit switched off opens nothing", [gone, back])
    absent = signed_in(20)
with db.connect() as conn:
    conn.execute("UPDATE web_sessions SET created_at = ? WHERE account_id = ?", (ago(400), READER))
check(web_sessions.clean_up() == 0 and len(records()) == 1, "without a limit the clean-up leaves an old sign-in that is used")
db.set_settings({web_sessions.LIMIT_ENABLED: "1", web_sessions.LIMIT_DAYS: "30"})
check(web_sessions.clean_up() == 1 and records() == [], "with it the clean-up takes what is over the limit")
kept = []
for sent in ("", "abc", "0", "9999", "-3"):
    limit(admin, session_limit_enabled="on", session_limit_days="12")
    limit(admin, session_limit_enabled="on", session_limit_days=sent)
    kept.append(web_sessions.limit_days())
check(kept == [12, 12, 1, 365, 1], "an empty or a senseless number keeps the saved one, one out of the range goes to its edge", kept)
limit(admin, session_limit_enabled="on", session_limit_days="12")
limit(admin, session_limit_days="12")
check(web_sessions.limit_setting() == (False, 12) and web_sessions.limit_days() == 0, "unticked: off, the number stays for the next time", web_sessions.limit_setting())
reader = signed_in(0)
refused = limit(reader, session_limit_enabled="on", session_limit_days="300")
check(refused.status_code == 403 and web_sessions.limit_setting() == (False, 12), "a reader does not set it", [refused.status_code, web_sessions.limit_setting()])
limit(admin, session_limit_enabled="on", session_limit_days="7")
check(not opens(signed_in(8, "admin", "longpassword")), "it holds for the administrator as well")
db.set_settings({web_sessions.LIMIT_ENABLED: "1", web_sessions.LIMIT_DAYS: "30"})

print("--- D) what begins the days again ---")
client = signed_in(20)
began = records()[0]["created_at"]
other = login("reader", "readerpass")
client.post("/account/sign-out-others", follow_redirects=False)
check([r["created_at"] for r in records()] == [began] and opens(client) and not opens(other),
      "signing out other devices proves nothing: the days go on, the others are out", [began, records()])
with db.connect() as conn:
    conn.execute("UPDATE web_sessions SET created_at = ?", (ago(31),))
check(not opens(client), "... so this one ends when it would have ended")
client = signed_in(20)
began, twin = records()[0]["created_at"], copy_of(client)
slower = meanwhile("/account/sign-out-others", client, lambda: twin.post("/account/sign-out-others", follow_redirects=False))
check([r["created_at"] for r in records()] == [began] and opens(twin), "two such requests of one sign-in at once do not begin the days either", [began, records()])
check("set-cookie" not in slower.headers and slower.headers["location"] == "/account#devices",
      "... and the slower one leaves the browser the cookie of the faster (a button pressed twice)", dict(slower.headers))
thief, owner = signed_in(20), login("reader", "readerpass")
meanwhile("/account/sign-out-others", thief, lambda: owner.post("/account/sign-out-others", follow_redirects=False))
check(opens(owner) and not opens(thief) and len(records()) == 1, "a stolen sign-in the owner ends meanwhile does not come back and does not put the owner out", records())
client = signed_in(20)
client.post("/login", data={"username": "reader", "password": "readerpass", "method": "local"}, follow_redirects=False)
check(len(records()) == 1 and records()[0]["created_at"] > ago(1), "a password at the sign-in page begins them, in a browser that is signed in too", records())
client = signed_in(20)
client.post("/account/password", data={"current_password": "readerpass", "password": "readerpass2", "password_again": "readerpass2"}, follow_redirects=False)
fresh = [r["created_at"] for r in records() if r["created_at"] > ago(1)]
check(opens(client) and len(fresh) == 1, "a changed password does: the current one was asked for", records())
accounts.set_password(READER, "readerpass", "readerpass")

print("--- E) people are told ---")
client = signed_in(31)
by_itself = client.get("/partials/now-playing", headers={"X-Requested-With": "fetch"}, follow_redirects=False)
check("set-cookie" not in by_itself.headers, "a card that asks by itself leaves the cookie alone")
first = client.get("/account").text
check('action="/login"' in first and "Your sign-in has expired" in first, "the page a person opens leads to the sign-in, and it says why")
check("Your sign-in has expired" not in client.get("/login").text, "once")
check("Your sign-in has expired" not in TestClient(web.app).get("/account").text, "somebody who was not signed in reads nothing of the kind")
client = signed_in(31)
answer = client.get("/login")
check("Your sign-in has expired" in answer.text and answer.headers.get("cache-control") == "no-store" and "no-store" not in client.get("/login").headers.get("cache-control", ""),
      "the browser does not keep the page with the word: Back would say it to somebody signed in again", dict(answer.headers))
client = signed_in(31)
client.get("/logout-that-is-no-page")                      # the word waits in the cookie
card = client.get("/login", headers={"X-Requested-With": "fetch"})
check("set-cookie" not in card.headers and "Your sign-in has expired" in client.get("/login").text, "a card's own request does not use the word up", dict(card.headers))
client = signed_in(31)
sent = client.post("/account/language", data={"ui_language": "es"}, follow_redirects=True)
check("Your sign-in has expired - nothing was saved." in sent.text, "a form sent after the end: the word says that nothing was saved", sent.text[:300])
client = signed_in(31, "admin", "longpassword")
big = {"file": ("history.tsv", b"x" * (2 * 1024 * 1024))}
sent = client.post("/settings/import/playback-reporting-file", files=big, follow_redirects=False)
stranger = TestClient(web.app).post("/settings/import/playback-reporting-file", files=big, follow_redirects=False)
check((sent.status_code, sent.headers.get("location"), stranger.status_code) == (303, "/login", 413),
      "a big file sent after the end leads to the sign-in too, a stranger's is still too large", [sent.status_code, stranger.status_code])
db.set_setting(web_sessions.LIMIT_DAYS, "45")
client = signed_in(20)
until = formatting.datetime_human((datetime.strptime(records()[0]["created_at"], db.TIME_FORMAT) + timedelta(days=45)).strftime(db.TIME_FORMAT))
mine = client.get("/account").text
check(until in mine and "14 days without a visit end it too" in mine, "My account says until when this sign-in lasts at the longest, and what else ends it", until)
looked = []
real_settings, db._stored_settings = db._stored_settings, lambda: looked.append(1) or real_settings()
web_sessions.limit_setting()
db._stored_settings = real_settings
check(len(looked) == 1, "the switch and the number come from one moment, a save in between mixes nothing", len(looked))
db.set_setting(web_sessions.LIMIT_ENABLED, "0")
check("at the longest" not in client.get("/account").text, "without a limit it says nothing")

print("--- F) accounts left out ---")
db.set_settings({web_sessions.LIMIT_ENABLED: "1", web_sessions.LIMIT_DAYS: "30"})


def window(page: str) -> dict[str, bool]:
    """The accounts the window offers, in their order: {account's id: ticked}. Its boxes belong to the card's form."""
    part = page[page.index('id="modal-keep-signed-in"'):]
    boxes = re.findall(r'<input[^>]*name="keep_signed_in"[^>]*form="sign-in-limit-form"[^>]*>', part[:part.index("</dialog>")])
    return {re.search(r'value="(\d+)"', box).group(1): " checked" in box for box in boxes}     # type: ignore[union-attr]


def named(page: str) -> str:
    """Whom the card names."""
    return re.search(r'class="chosen-names"[^>]*>(.*?)</span>', page, re.S).group(1)            # type: ignore[union-attr]


def leave_out(client: TestClient, *ids: Any) -> Any:
    """The card saved as it is, with these accounts ticked in its window."""
    enabled, days = web_sessions.limit_setting()
    return limit(client, session_limit_enabled="on" if enabled else "", session_limit_days=str(days), keep_signed_in=[str(one) for one in ids])


def left_out() -> set[int]:
    return {row["id"] for row in accounts.all_accounts() if row["keep_signed_in"]}


lines: list[str] = []
listener = logging.Handler()
listener.emit = lambda record: lines.append(record.getMessage())         # type: ignore[method-assign]
accounts.log.addHandler(listener)
accounts.log.setLevel(logging.INFO)
VIEWER = accounts.create("viewer", "viewerpassword")
with db.connect() as conn:
    conn.execute("UPDATE accounts SET jellyfin_user_id = 'u1' WHERE id = ?", (VIEWER,))
admin = signed_in(0, "admin", "longpassword")
page = admin.get("/settings?section=accounts").text
check(window(page) == {str(ADMIN): False, str(READER): False, str(SCREEN): False, str(VIEWER): False} and named(page) == "no account",
      "the window offers every account, one from Jellyfin too, and none is left out by itself", [window(page), named(page)])
check(re.search(r'<form[^>]*id="sign-in-limit-form"[^>]*autocomplete="off"', page) is not None, "Back does not let the browser tick by the order of the boxes")
screen, reader = signed_in(500, "screen", "screenpassword"), signed_in(500)
lines.clear()
answer = leave_out(admin, SCREEN)
page = admin.get("/settings?section=accounts").text
check(answer.status_code == 303 and answer.headers["location"] == "/settings?section=accounts#sign-in-limit" and left_out() == {SCREEN},
      "the one ticked is saved, the page comes back to the card", [answer.status_code, dict(answer.headers), left_out()])
check(list(window(page).items())[0] == (str(SCREEN), True) and named(page) == "screen", "the card names it and the window has it first", [window(page), named(page)])
leave_out(admin, SCREEN)
check(lines == ["account screen is left out of the limit of a sign-in's length"], "the log says so, once", lines)
check(opens(screen) and not opens(reader), "its sign-in goes on after 500 days, the others' ended at 30")
check("at the longest" not in screen.get("/account").text, "its My account promises no end")
web_sessions.clean_up()
check(len(records(SCREEN)) == 1 and opens(screen), "the clean-up leaves it")
check(not opens(signed_in(500, "screen", "screenpassword", unused=15)), "14 days without a visit end it like everybody's")
signed_in(500, "screen", "screenpassword", unused=15)
check(web_sessions.clean_up() == 1 and records(SCREEN) == [], "and the clean-up takes it then")
leave_out(admin, SCREEN, ADMIN, 99999, "abc", -1, "")
check(left_out() == {SCREEN, ADMIN}, "an administrator can be left out too, a number that is no account does nothing", left_out())
admin = signed_in(8, "admin", "longpassword")
limit(admin, session_limit_enabled="on", session_limit_days="7", keep_signed_in=[str(SCREEN), str(ADMIN)])
check(opens(admin) and not opens(signed_in(8)) and left_out() == {SCREEN, ADMIN}, "a lower number does not touch them, only the others", left_out())
leave_out(admin, *(one for one, ticked in window(admin.get("/settings?section=accounts").text).items() if ticked))
check(left_out() == {SCREEN, ADMIN}, "the window sent back as it came changes nothing", left_out())
refused = leave_out(signed_in(0), READER)
check(refused.status_code == 403 and left_out() == {SCREEN, ADMIN}, "a reader does not leave themselves out", [refused.status_code, left_out()])
screen = signed_in(20, "screen", "screenpassword")
lines.clear()
leave_out(admin, ADMIN)
check(records(SCREEN) == [] and not opens(screen), "unticked: the limit holds again, at once")
check(lines == ["the limit of a sign-in's length holds for account screen again"], "and the log says so", lines)
many = [accounts.create(f"screen{n}", "screenpassword") for n in range(7)]
leave_out(admin, ADMIN, *many)
check(named(admin.get("/settings?section=accounts").text) == "admin, screen0, screen1, screen2, screen3 +3", "of many the card names five",
      named(admin.get("/settings?section=accounts").text))
leave_out(admin, *many)
check(max(many) >= 10 and left_out() == set(many) and not opens(admin), f"account 1 is not ticked with account {max(many)}, and signs in again after its 8 days", left_out())
admin = signed_in(0, "admin", "longpassword")
leave_out(admin)
check(left_out() == set(), "nothing ticked: nobody is left out", left_out())


def asks_meanwhile(**fields: Any) -> list[bool]:
    """The administrator saves the card, and the screen asks after every write of it: is it signed in each time?"""
    answers = []
    real = db.set_settings, accounts.save_keep_signed_in

    def then_asks(write: Any) -> Any:
        def both(*args: Any) -> None:
            write(*args)
            answers.append(opens(screen))
        return both

    db.set_settings, accounts.save_keep_signed_in = map(then_asks, real)
    try:
        limit(admin, **fields)
    finally:
        db.set_settings, accounts.save_keep_signed_in = real
    return answers


limit(admin, session_limit_days="7")
screen = signed_in(500, "screen", "screenpassword")
answers = asks_meanwhile(session_limit_enabled="on", session_limit_days="7", keep_signed_in=[str(SCREEN)])
check(len(answers) > 3 and all(answers) and left_out() == {SCREEN}, "the limit switched on and the account left out in one save: no request in between ends its sign-in", answers)
answers = asks_meanwhile(session_limit_days="7")
check(len(answers) > 3 and all(answers) and left_out() == set(), "nor when both are taken back", answers)
limit(admin, session_limit_enabled="on", session_limit_days="7")
check(web_sessions.limit_days({"id": 1}) == 7, "a restored backup of an older version has no such column until the restart: the limit holds")

print()
print("DONE - failures:", failures)
sys.exit(1 if failures else 0)
