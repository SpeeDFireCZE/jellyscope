# -*- coding: utf-8 -*-
r"""A backup is restored alone, and the person who restored it is told how it went (the audit of 22 Dec 2026, A3-05, A2-05).

* A synchronisation of an *Arr app, of Seerr, of music or of books, or any scheduled task, writes its mark "read until
  now" into the restored database: what lies between the backup and today was never downloaded again. The restore is
  refused while one runs, and none starts until the application restarts.
* Every session ends with a restore, so the message about it went with the session: a bare sign-in page, no word
  whether it worked nor where the state before it is.
* The addresses blocked at the time of the backup came back: whoever was unblocked since was refused with the right
  password - and everybody has to sign in after a restore.

Run:
    .venv/bin/python tests/test_restore_alone.py
"""
from __future__ import annotations

import asyncio
import os
import re
import sys
import tempfile
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))
sys.path.insert(0, str(PROJECT / "tests"))

_tmp = tempfile.mkdtemp()
os.environ["JELLYSCOPE_HOME"] = _tmp
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "restore-alone.db")
os.environ["SECRET_KEY"] = "restore-alone-test-key-long-enough"
os.environ["JELLYFIN_URL"] = "http://127.0.0.1:1"
os.environ["JELLYFIN_API_KEY"] = "x"
os.environ["JELLYSCOPE_DEMO"] = "0"
os.environ["UI_LANGUAGE"] = "en"

import httpx  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from _package import substitute  # noqa: E402
from jellyscope import accounts, books, db, music, seerr, tasks, web  # noqa: E402
from jellyscope.arr import sonarr  # noqa: E402
from jellyscope.web import settings as web_settings  # noqa: E402

failures = 0


def check(condition: bool, label: str) -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label}")
    if not condition:
        failures += 1


BUSY = "Another task is already running, wait for it to finish."
FOLDER = Path(_tmp) / "backups"
db.init_db()
db.set_settings({"backup_path": str(FOLDER), "ui_language": "en", "arr_sonarr_enabled": "1",
                 "arr_sonarr_url": "http://127.0.0.1:1", "arr_sonarr_api_key": "k" * 32})
accounts.create("admin", "longpassword", is_admin=True)
restarts: list[bool] = []
substitute(web_settings, "_schedule_restart", lambda: restarts.append(True))


def make_backup() -> str:
    made = asyncio.run(tasks.backup_database())
    assert made["status"] == "ok", made
    return Path(made["file"]).name


def signed_in() -> TestClient:
    client = TestClient(web.app)
    answer = client.post("/login", data={"username": "admin", "password": "longpassword"}, follow_redirects=False)
    assert answer.status_code == 303, answer.text[:300]
    return client


def shown(html: str) -> str:
    """The text a person reads on a page."""
    return re.sub(r"\s+", " ", re.sub(r"<(script|style).*?</\1>|<[^>]+>", " ", html, flags=re.S))


db.set_setting("a_mark", "at the time of the backup")
CHOSEN = make_backup()
db.set_setting("a_mark", "today")
admin = signed_in()

print("--- a synchronisation is running: the restore is refused ---")
asked, answered = threading.Event(), threading.Event()


async def sonarr_answers(request: httpx.Request) -> httpx.Response:
    """A Sonarr in the middle of an answer."""
    asked.set()
    await asyncio.to_thread(answered.wait, 20)
    return httpx.Response(503)


def quietly(work: Callable[[], Any]) -> threading.Thread:
    def run() -> None:
        try:
            work()
        except Exception:  # noqa: BLE001 - only what goes on beside it is watched
            pass

    thread = threading.Thread(target=run)
    thread.start()
    return thread


syncing = quietly(lambda: asyncio.run(sonarr.synchronize(httpx.MockTransport(sonarr_answers))))
check(asked.wait(20) and sonarr.sync_running(), "Sonarr's own synchronisation runs")
answer = admin.post("/settings/backup/restore", data={"name": CHOSEN})
answered.set()
syncing.join(30)
db.forget_settings()
check(db.get_setting("a_mark") == "today" and not restarts and BUSY in answer.text,
      f"nothing is restored and the page says why (restarts: {len(restarts)}, {db.get_setting('a_mark')!r})")

for module, name in ((seerr, "Seerr"), (music, "music"), (books, "books")):
    put_back = substitute(module, "sync_running", lambda: True)
    try:
        answer = signed_in().post("/settings/backup/restore", data={"name": CHOSEN})
    finally:
        put_back()
    db.forget_settings()
    check(db.get_setting("a_mark") == "today" and not restarts and BUSY in answer.text, f"the same with {name}")
    db.set_setting("a_mark", "today")
    restarts.clear()
    tasks._restoring = False

tasks._running.add("tidy")
answer = signed_in().post("/settings/backup/restore", data={"name": CHOSEN})
tasks._running.discard("tidy")
db.forget_settings()
check(db.get_setting("a_mark") == "today" and not restarts and BUSY in answer.text, "the same with a scheduled task (tidying the data)")

print()
print("--- while a backup is being restored nothing starts and nobody changes anything ---")
ran: list[str] = []
real_start_now, real_restore = tasks._start_now, tasks.restore_backup


async def arr_task() -> dict[str, Any]:
    ran.append("arr")
    return {"status": "ok"}


def tick() -> None:
    """One pass of the scheduler with the *Arr synchronisation due."""
    tasks._start_now = lambda task: task.key == "arr"
    real = tasks.TASKS["arr"].runner
    object.__setattr__(tasks.TASKS["arr"], "runner", arr_task)
    try:
        asyncio.run(tasks._tick())
    finally:
        tasks._start_now = real_start_now
        object.__setattr__(tasks.TASKS["arr"], "runner", real)


def restored_as(result: dict[str, Any], beside: Callable[[], None]) -> httpx.Response:
    """The route's restore ends with `result`; `beside` runs in its middle. Returns what the route answered."""
    under_way, go_on = threading.Event(), threading.Event()
    answers: list[httpx.Response] = []

    def held(name: str) -> dict[str, Any]:
        under_way.set()
        go_on.wait(20)
        return result

    client = signed_in()
    tasks.restore_backup = held
    route = quietly(lambda: answers.append(client.post("/settings/backup/restore", data={"name": CHOSEN}, follow_redirects=False)))
    try:
        assert under_way.wait(20)
        beside()
    finally:
        go_on.set()
        route.join(30)
        tasks.restore_backup = real_restore
    return answers[0]


beside_answers: list[httpx.Response] = []
other = signed_in()


def beside() -> None:
    tick()
    beside_answers.append(other.post("/settings/tasks/run", data={"key": "arr"}, follow_redirects=False))
    beside_answers.append(other.post("/settings/backup/restore", data={"name": CHOSEN}, follow_redirects=False))
    beside_answers.append(other.get("/settings?section=tasks"))


answer = restored_as({"status": "error", "message": "It did not work."}, beside)
check(ran == [], f"the scheduler starts no task ({ran})")
check([r.status_code for r in beside_answers] == [503, 503, 200]
      and "A backup is being restored." in shown(beside_answers[0].text),
      f"a change is refused with the reason, pages open ({[r.status_code for r in beside_answers]})")
check(answer.status_code == 303 and not restarts, f"the restore failed: back to Settings, no restart ({answer.status_code})")
tick()
check(ran == ["arr"], f"and the tasks go on ({ran})")
check(signed_in().post("/settings/tasks/run", data={"key": "nonsense"}, follow_redirects=False).status_code == 303,
      "and so do changes")

ran.clear()
answer = restored_as({"status": "ok", "file": CHOSEN, "safety": "jellyscope-before.db"}, lambda: None)
tick()
check(restarts == [True] and ran == [], f"after one that went through nothing starts until the restart ({ran})")
restarts.clear()
tasks._restoring = False                     # the restart

print()
print("--- the answer says how it went, and one can sign in ---")
ADDRESS = "testclient"
accounts.block_permanently(ADDRESS)
accounts.block_permanently("10.0.0.7")
CHOSEN = make_backup()
accounts.unblock(ADDRESS)                    # manage.py unblock: nobody could sign in
accounts.block_permanently("10.0.0.9")       # and today somebody guesses passwords from there
admin = signed_in()
page = admin.get("/settings?section=tasks").text
check("API keys go back to that time too" in page, "the question before it says that accounts, passwords and API keys go back as well")
answer = admin.post("/settings/backup/restore", data={"name": CHOSEN}, follow_redirects=False)
text = shown(answer.text)
safety = next((p.name for p in FOLDER.iterdir() if "before-restore" in p.name and p.name in text), "")
check(answer.status_code == 200 and CHOSEN in text and bool(safety) and "sign in again" in text,
      f"the answer names the backup and the one of the state before ({answer.status_code}, {safety or 'no name'})")
nonce = re.search(r"'nonce-([^']+)'", answer.headers.get("content-security-policy", ""))
check(nonce is not None and f'<script nonce="{nonce.group(1)}">' in answer.text and "/health" in answer.text,
      "it waits for the restart by itself")
check(restarts == [True], f"and the restart is on its way ({restarts})")
tasks._restoring = False
db.forget_settings()
again = TestClient(web.app).post("/login", data={"username": "admin", "password": "longpassword"}, follow_redirects=False)
check(again.status_code == 303, f"an address unblocked since the backup signs in ({again.status_code})")
blocked = {row["ip"] for row in accounts.list_blocks() if row["active"]}
check(blocked == {"10.0.0.7", "10.0.0.9"}, f"today's blocks hold ({sorted(blocked)})")

print()
print(f"DONE - failures: {failures}")
sys.exit(1 if failures else 0)
