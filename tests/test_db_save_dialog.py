# -*- coding: utf-8 -*-
"""Settings -> Database: one Save button, and a window that asks whether to copy the data (7 Dec 2026).

The owner: "when saving, a pop-up asks whether I want to copy the data too - not a separate button to do step by
step". Saving the running database with other settings (the pool) saves at once. Saving another database tests the
connection and opens the window, drawn open by the server (it works without JavaScript too): copy the data and
save, save without copying (a database that already holds the data), or cancel. Nothing is saved before a choice.

Run:
    .venv/bin/python tests/test_db_save_dialog.py
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import sys
import tempfile
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))
sys.path.insert(0, str(PROJECT / "tests"))

_tmp = tempfile.mkdtemp()
os.environ["JELLYSCOPE_HOME"] = _tmp
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "running.db")
os.environ["SECRET_KEY"] = "db-save-dialog-test-key-long-enough-01234567"
os.environ["JELLYFIN_URL"] = "http://127.0.0.1:1"
os.environ["JELLYFIN_API_KEY"] = "test-key"
os.environ["JELLYSCOPE_DEMO"] = "0"

from fastapi.testclient import TestClient  # noqa: E402

from _network import refuse_network  # noqa: E402
from _package import substitute  # noqa: E402
from jellyscope import accounts, db, dbmigrate, web  # noqa: E402
from jellyscope.web import settings as web_settings  # noqa: E402

failures = 0


def check(condition: bool, label: str, detail: str = "") -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label} {detail if not condition else ''}")
    if not condition:
        failures += 1


refuse_network()
db.init_db()
# A switch to another database restarts the application at once (audit 14 Dec 2026, A3-09): what the collector and
# the tasks wrote until a manual restart stayed in the old database. Here the restart is only counted.
restarts: list[bool] = []
restore_restart = substitute(web_settings, "_schedule_restart", lambda: restarts.append(True))
running = db.database_config()
accounts.create("boss", "longpassword", is_admin=True)
admin = TestClient(web.app)
admin.post("/login", data={"username": "boss", "password": "longpassword"})
CONFIG = Path(_tmp) / "data" / "database.json"


def saved() -> dict:
    return json.loads(CONFIG.read_text(encoding="utf-8")) if CONFIG.exists() else {}


def post(action: str, path: str) -> str:
    """The form as the page sends it, SQLite at `path` (the page after the redirect: a message and the window once)."""
    return admin.post("/settings/database", data={"kind": "sqlite", "sqlite_path": path, "action": action}).text


def window_open(html: str) -> bool:
    return re.search(r'<dialog[^>]*id="modal-db-copy"[^>]*data-open-on-load', html) is not None


print("--- one Save button ---")
page = admin.get("/settings?section=database").text
form = page[page.index('action="/settings/database"'):page.index("</form>", page.index('action="/settings/database"'))]
actions = re.findall(r'name="action" value="(\w+)"', form)
check(actions == ["test", "save"], f"the form: Test connection and Save, no separate copy button ({actions})")
check(not window_open(page), "no window before saving")

print("--- the running database with other settings: saved at once ---")
if running.is_postgres:                             # the empty password field keeps the known one
    page = admin.post("/settings/database", data={
        "kind": "postgres", "pg_host": running.host, "pg_port": str(running.port), "pg_database": running.database,
        "pg_user": running.user, "pg_use_pool": "1", "action": "save"}).text
    same = saved().get("database") == running.database and saved().get("use_pool") is True
else:
    page = post("save", running.path)
    same = saved().get("path") == running.path
check(not window_open(page) and same and "Database settings saved" in page, "the same database: saved, no window",
      f"({ {k: v for k, v in saved().items() if k != 'password'} })")
check(not restarts, f"...and no restart: the same database holds at once ({restarts})")

print("--- another database: the window asks first ---")
CONFIG.unlink()
target = str(Path(_tmp) / "new.db")
page = post("save", target)
check(window_open(page) and not CONFIG.exists(), "another database: the window opens, nothing saved yet")
dialog = page[page.index('id="modal-db-copy"'):page.index("</dialog>", page.index('id="modal-db-copy"'))]
check("Copy the data into the new database?" in dialog and target in dialog, "...it names the target", f"({dialog[:300]})")
choices = re.findall(r'<button[^>]*form="db-form"[^>]*name="action" value="(\w+)"', dialog)
check(choices == ["copy_and_save", "save_without_copy"], f"...copy and save, or save without copying ({choices})")
check("data-close-modal" in dialog, "...or cancel")
check("The copy empties the target database first" in dialog and "do NOT run the transfer" in dialog,
      "...with the warnings that were under the buttons")
check(re.search(r'name="sqlite_path"[^>]*value="' + re.escape(target) + '"', page) is not None,
      "the form keeps the new database while the window asks")

print("--- copy and save ---")
page = post("copy_and_save", target)
check(saved().get("path") == target, f"saved after the copy ({saved()})")
copied = sqlite3.connect(target).execute("SELECT username FROM accounts").fetchall()
check(copied == [("boss",)], f"the data is in the new database ({copied})")
check("Copied" in page and "restarting on the new database" in page and not window_open(page),
      "it says so and restarts on the new database")
check(len(restarts) == 1, f"...at once, nothing written meanwhile stays in the old one ({restarts})")

print("--- save without copying ---")
other = str(Path(_tmp) / "other.db")
page = post("save_without_copy", other)
# The connection test creates the file of a new SQLite database; nothing is copied into it.
tables = sqlite3.connect(other).execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall() \
    if Path(other).exists() else []
check(saved().get("path") == other and not tables, "saved, nothing copied", f"({saved()} {tables})")
check(len(restarts) == 2 and "restarting on the new database" in page, f"...and it restarts on it too ({restarts})")

print("--- a copy that fails saves nothing ---")
CONFIG.write_text(json.dumps({"kind": "sqlite", "path": running.path}), encoding="utf-8")
real_copy = dbmigrate.copy_all
dbmigrate.copy_all = lambda source, target: {"status": "error", "message": "the target is full"}
try:
    page = post("copy_and_save", str(Path(_tmp) / "broken.db"))
finally:
    dbmigrate.copy_all = real_copy
check(saved().get("path") == running.path and "the target is full" in page, "the old settings stay, the reason is shown")
check(len(restarts) == 2, f"...and nothing restarts ({restarts})")

print("--- a button this version does not have: an older page's form does nothing ---")
# "migrate" was the page's second button until 7 Dec 2026. An action the route does not know used to go on to "save
# without copying": the application would have restarted on an empty database (the audit of 22 Dec 2026).
for action in ("migrate", "something"):
    older = Path(_tmp) / f"{action}.db"
    page = post(action, str(older))
    check(saved().get("path") == running.path and len(restarts) == 2 and not older.exists()
          and "This page is from an older version of the app" in page,
          f"{action}: nothing saved, copied nor restarted, the page says why ({saved().get('path')}, {restarts}, {older.exists()})")

print("--- the real restart, scheduled from the route ---")
# The route is a plain def: FastAPI runs it in a worker thread, where there is no event loop, and the restart's
# asyncio.create_task raised RuntimeError - a 500, database.json already written, the process still on the old
# database (the final review of 14 Dec 2026). Here only os.execve is stood in for; the client runs as a context
# manager, so its event loop lives on after the answer like the server's does.
import time  # noqa: E402

restore_restart()
replaced: list[list[str]] = []
real_execve = os.execve
os.execve = lambda path, arguments, environment: replaced.append(list(arguments))
CONFIG.write_text(json.dumps({"kind": "sqlite", "path": running.path}), encoding="utf-8")
try:
    with TestClient(web.app) as live:
        live.post("/login", data={"username": "boss", "password": "longpassword"})
        answer = live.post("/settings/database", follow_redirects=False,
                           data={"kind": "sqlite", "sqlite_path": str(Path(_tmp) / "restart.db"),
                                 "action": "save_without_copy"})
        for _ in range(50):
            if replaced:
                break
            time.sleep(0.1)
finally:
    os.execve = real_execve
check(answer.status_code == 303 and len(replaced) == 1,
      f"the answer is the redirect and the process is replaced by itself a moment later ({answer.status_code}, {replaced})")
CONFIG.write_text(json.dumps({"kind": "sqlite", "path": running.path}), encoding="utf-8")

print("--- in a browser: the window opens by itself, modal ---")
try:
    import _browser  # noqa: E402 - dev only (not in prod)
except ImportError:
    _browser = None

if _browser is None or not _browser.is_available():
    print("Chrome, websockets or the browser helper is missing - the browser part is skipped.")
else:
    import asyncio

    import socket

    import _network
    import websockets
    # The browser talks to the app and its own DevTools on this machine: the guard of the parts above steps aside.
    socket.create_connection, socket.getaddrinfo = _network._REAL["create_connection"], _network._REAL["getaddrinfo"]
    socket.socket.connect, socket.socket.connect_ex = _network._REAL["connect"], _network._REAL["connect_ex"]
    CONFIG.write_text(json.dumps({"kind": "sqlite", "path": running.path}), encoding="utf-8")
    address, server = _browser.start_app(web.app)
    in_browser = str(Path(_tmp) / "browser.db")

    async def in_chrome() -> None:
        chrome, ws_address = await _browser.open_chrome(1280, 860)
        try:
            async with websockets.connect(ws_address, max_size=50_000_000) as ws:
                page = _browser.Browser(ws)
                await page.enable()
                for name, value in _browser.sign_in(address, "boss", "longpassword"):
                    await page.command("Network.setCookie", name=name, value=value, url=address)

                async def save() -> None:
                    await page.js(f"document.querySelector('[name=sqlite_path]').value = {json.dumps(in_browser)}")
                    await page.click("button[name=action][value=save]", scroll=True)

                await page.command("Page.navigate", url=address + "/settings?section=database")
                await page.until("!!document.querySelector('[name=sqlite_path]')")
                await save()
                opened = await page.until("!!document.querySelector('#modal-db-copy:modal')")
                inside = await page.js("!!(document.activeElement && document.activeElement.closest('#modal-db-copy'))")
                check(opened and inside, "Save opens the window as a modal one, the focus in it",
                      "(base.js runs in the page's head: the window is not there yet)")
                await page.click("#modal-db-copy [data-close-modal]")
                closed = await page.until("!document.querySelector('#modal-db-copy[open]')")
                check(closed and saved().get("path") == running.path, "Cancel closes it, nothing saved")
                await save()
                await page.until("!!document.querySelector('#modal-db-copy:modal')")
                await page.click("#modal-db-copy button[value=copy_and_save]")
                done = await page.until("document.body.innerText.indexOf('Copied') >= 0", 10)
                check(done and saved().get("path") == in_browser, "Copy the data and save: copied, saved, said")
                check(not page.js_errors and not page.csp, f"no script errors ({page.js_errors} {page.csp})")
        finally:
            chrome.kill()

    try:
        asyncio.run(in_chrome())
    finally:
        server.should_exit = True

print()
print(f"DONE - failures: {failures}")
sys.exit(1 if failures else 0)
