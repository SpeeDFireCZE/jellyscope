# -*- coding: utf-8 -*-
"""The first run: one administrator, whoever clicks how many times.

The check "no account yet" and the insert were apart by the password's hash (0.1-1 s). A double click on "Create account"
showed "Internal Server Error" as the application's very first page - the second insert broke the unique name - and two
people at the same moment both became administrators (the audit of 22 Dec 2026, A2-11). The same double click in
Settings -> Accounts was a 500 as well.

Run:
    .venv/bin/python tests/test_first_run.py
    .venv/bin/python .superpowers/tools/test_on_pg.py tests/test_first_run.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))
sys.path.insert(0, str(PROJECT / "tests"))

_tmp = tempfile.mkdtemp()
os.environ["JELLYSCOPE_HOME"] = _tmp
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "first-run.db")
os.environ["SECRET_KEY"] = "first-run-test-key-long-enough-0123456789"
os.environ["JELLYFIN_URL"] = "http://127.0.0.1:1"
os.environ["JELLYFIN_API_KEY"] = "test-key"

from _network import refuse_network  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from jellyscope import accounts, db, web  # noqa: E402

failures = 0


def check(condition: bool, label: str) -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label}")
    if not condition:
        failures += 1


refuse_network()
db.init_db()
# Every request waits at the hash until all of them are there: the worst moment, every time.
gate = threading.Barrier(2)
real_hash = accounts.hash_password


def hash_at_once(password: str) -> str:
    made = real_hash(password)
    try:
        gate.wait(5)
    except threading.BrokenBarrierError:
        pass
    return made


def at_once(address: str, forms: list[dict[str, str]], clients: list[TestClient]) -> list[tuple[int, str]]:
    answers: list[tuple[int, str]] = [(0, "")] * len(forms)

    def send(number: int) -> None:
        response = clients[number].post(address, data=forms[number], follow_redirects=False)
        answers[number] = (response.status_code, response.headers.get("location", ""))

    gate.reset()
    accounts.hash_password = hash_at_once                                # type: ignore[assignment]
    threads = [threading.Thread(target=send, args=(number,)) for number in range(len(forms))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    accounts.hash_password = real_hash                                   # type: ignore[assignment]
    return answers


def form(name: str) -> dict[str, str]:
    return {"username": name, "password": "longpassword", "password_again": "longpassword", "ui_language": "en"}


print("--- two people at the first page at the same moment ---")
clients = [TestClient(web.app, raise_server_exceptions=False) for _ in range(2)]
answers = at_once("/setup", [form("petr"), form("jana")], clients)
rows = [(row["username"], bool(row["is_admin"])) for row in accounts.all_accounts()]
check(len(rows) == 1 and rows[0][1] and sorted(status for status, _ in answers) == [303, 303] and {place for _, place in answers} == {"/settings", "/login"},
      f"one administrator, the other one is sent to the sign-in ({rows}, {answers})")
check(TestClient(web.app).get("/setup", follow_redirects=False).headers.get("location") == "/login", "and the first page is closed")

print("--- a double click ---")
with db.connect() as conn:
    conn.execute("DELETE FROM accounts")
    conn.commit()
browser = TestClient(web.app, raise_server_exceptions=False)
answers = at_once("/setup", [form("petr"), form("petr")], [browser, browser])
check(len(accounts.all_accounts()) == 1 and all(status == 303 for status, _ in answers), f"no error page, one account ({answers})")
check(TestClient(web.app).post("/login", data={"username": "petr", "password": "longpassword"}, follow_redirects=False).status_code == 303, "and it signs in")

print("--- the same double click in Settings -> Accounts ---")
admin = TestClient(web.app, raise_server_exceptions=False)
admin.post("/login", data={"username": "petr", "password": "longpassword"})
answers = at_once("/settings/accounts/create", [form("reader"), form("reader")], [admin, admin])
page = admin.get("/settings?section=accounts").text
check([row["username"] for row in accounts.all_accounts()].count("reader") == 1 and all(status == 303 for status, _ in answers), f"one account, no error page ({answers})")
try:
    accounts.create("Reader", "longpassword")
    said = ""
except accounts.AccountError as error:
    said = str(error)
check(bool(said), f"a name that is taken is a sentence ({said!r})")

print()
print(f"DONE - failures: {failures}")
sys.exit(1 if failures else 0)
