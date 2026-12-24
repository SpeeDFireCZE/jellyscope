# -*- coding: utf-8 -*-
r"""The folder with the backups: slow, away, shared with other files - and everything in it can be reached (the audit of
22 Dec 2026, A3-01, 07, 08, 13, 14, 17).

* Every operation in it waits for the disk or the share it lies on, so none runs on the web's event loop: a sleeping NAS
  stopped the pages and the collector for as long as it woke up.
* Only ten backups were listed, and none while no folder was set - the copies made before deleting lie in data/backups
  then, and the page named one of them as the only way back.
* The rotation deletes only what it made itself.
* The backup before the conversion goes after 30 days with the backup task off too.
* A look at the page while the disk is away does not forget the forgotten viewers.

Run:
    .venv/bin/python tests/test_backup_folder.py
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import tempfile
import threading
import time
from datetime import date, timedelta
from pathlib import Path
from typing import Any

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))
sys.path.insert(0, str(PROJECT / "tests"))

_tmp = tempfile.mkdtemp()
HOME = Path(_tmp)
os.environ["JELLYSCOPE_HOME"] = _tmp
os.environ["DATABASE_PATH"] = str(HOME / "data" / "jellyscope-main.db")
os.environ["SECRET_KEY"] = "backup-folder-test-key-long-enough"
os.environ["JELLYFIN_URL"] = "http://127.0.0.1:1"
os.environ["JELLYFIN_API_KEY"] = "x"
os.environ["JELLYSCOPE_DEMO"] = "0"
os.environ["UI_LANGUAGE"] = "en"

from fastapi.testclient import TestClient  # noqa: E402

from _package import substitute  # noqa: E402
from jellyscope import accounts, conversion, db, purge, tasks, web  # noqa: E402
from jellyscope.web import settings as web_settings  # noqa: E402
from jellyscope.web import start  # noqa: E402

failures = 0


def check(condition: bool, label: str) -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label}")
    if not condition:
        failures += 1


db.init_db()
db.set_setting("ui_language", "en")
accounts.create("admin", "longpassword", is_admin=True)
substitute(web_settings, "_schedule_restart", lambda: setattr(tasks, "_restoring", False))
LIVE = Path(db.database_config().path)


def signed_in() -> TestClient:
    client = TestClient(web.app, raise_server_exceptions=False)
    client.post("/login", data={"username": "admin", "password": "longpassword"}, follow_redirects=False)
    return client


def played(viewer: str, count: int = 1) -> None:
    with db.connect() as conn:
        for number in range(count):
            conn.execute("INSERT INTO playback (session_key, user_id, user_name, started_at, last_seen_at, watched_seconds,"
                         " paused_seconds, is_active) VALUES (?, ?, ?, '2026-01-01 10:00:00', '2026-01-01 11:00:00', 3600, 0, 0)",
                         (f"{viewer}:{number}", viewer, viewer.title()))


def offered(html: str) -> list[str]:
    """The backups the page offers a Restore of."""
    return re.findall(r'action="/settings/backup/restore".*?name="name" value="([^"]+)"', html, re.S)


admin = signed_in()

print("--- no folder set: the copy made before deleting is offered, and comes back ---")
played("petr", 3)
admin.post("/settings/history/forget", data={"user_id": "petr"}, follow_redirects=False)
purge.empty_bin()                                    # the night: only the backup is left
page = admin.get("/settings?section=tasks").text
named = (purge.forgettings() or [{}])[0].get("backup_file", "")
check(bool(named) and named in offered(page), f"the file the window with the forgotten viewers names is there to restore ({named}, {offered(page)})")
check("You upload a backup" not in page and "Restore it under Existing backups" in page, "and the window says where")
answer = admin.post("/settings/backup/restore", data={"name": named}, follow_redirects=False)
db.forget_settings()
check(answer.status_code == 200 and db.query_value("SELECT COUNT(*) FROM playback WHERE user_id = 'petr'") == 3,
      f"restored, the viewer's plays are back ({answer.status_code})")

print()
print("--- a folder set later: the older copies stay in reach, and none is left out ---")
FOLDER = HOME / "nas" / "backups"
FOLDER.mkdir(parents=True)
admin = signed_in()
db.set_settings({"backup_path": str(FOLDER), "backup_keep": "30"})
for day in range(1, 26):
    file = FOLDER / f"jellyscope-202611{day:02d}-030000.db"
    file.write_bytes(b"x")
    os.utime(file, (time.time() - 86400 * (40 - day),) * 2)
page = admin.get("/settings?section=tasks").text
check(len(offered(page)) >= 26 and named in offered(page), f"all of them are listed ({len(offered(page))})")
rows = re.findall(r"<tr class=\"([^\"]*)\">\s*<td><code[^>]*>jellyscope-", page) or ["no class"]
check(rows[0] == "" and "extra-row" in rows[-1] and "show the whole table" in page and 'id="table-window"' in page,
      f"the long list is shortened like the others, the rest is a click away ({rows[:1]}, {rows[-1:]})")
oldest = "jellyscope-20261101-030000.db"
check(admin.get(f"/settings/backup/download?name={oldest}").status_code == 200, "the oldest one can be downloaded")
check(admin.post("/settings/backup/delete", data={"name": oldest}).status_code == 200 and not (FOLDER / oldest).exists(), "and deleted")

print()
print("--- the rotation deletes only its own files ---")
kept = FOLDER / "jellyscope-before-the-big-cleanup-KEEP.db"
kept.write_bytes(b"x")
os.utime(kept, (1, 1))
db.set_setting("backup_keep", "2")
made = asyncio.run(tasks.backup_database())
left = sorted(p.name for p in FOLDER.iterdir())
check(made["status"] == "ok" and kept.exists() and len(left) == 3, f"a copy put aside under a name of one's own stays ({left})")
db.set_settings({"backup_path": str(LIVE.parent), "backup_keep": "1"})
for _ in range(3):
    made = asyncio.run(tasks.backup_database())
check(LIVE.exists() and db.query_value("SELECT COUNT(*) FROM accounts") == 1, "the running database, called jellyscope-main.db in the same folder, too")
listed = [row["name"] for row in tasks.list_backups()]
admin.post("/settings/backup/delete", data={"name": LIVE.name})
check(LIVE.name not in listed and Path(made["file"]).name in listed and LIVE.exists(), f"and it is not offered among its backups ({listed})")
db.set_settings({"backup_path": str(FOLDER), "backup_keep": "7"})

print()
print("--- the backup before the conversion goes after its days, with the backup task off ---")
old_day = date.today() - timedelta(days=31)
fallback = tasks.fallback_backup_folder()
old_copies = [folder / f"jellyscope-{old_day:%Y%m%d}-101010-before-conversion.db" for folder in (FOLDER, fallback)]
young = fallback / f"jellyscope-{date.today() - timedelta(days=29):%Y%m%d}-101010-before-conversion.db"
for file in (*old_copies, young):
    file.write_bytes(b"x")
asyncio.run(start._tidy_files())
check(not any(f.exists() for f in old_copies) and young.exists(), f"at the start, in both folders ({[f.exists() for f in old_copies]}, {young.exists()})")

print()
print("--- the disk is away for a moment ---")
played("jana")
admin.post("/settings/history/forget", data={"user_id": "jana"}, follow_redirects=False)
purge.empty_bin()
AWAY = HOME / "away"
(HOME / "nas").rename(AWAY)
status = admin.get("/settings?section=tasks").status_code
AWAY.rename(HOME / "nas")
names = [row["user_id"] for row in purge.forgettings()]
check(status == 200 and "jana" in names, f"the page opens and nobody is forgotten for good by it ({status}, {names})")
for file in FOLDER.glob("*before-delete*"):
    file.unlink()
names = [row["user_id"] for row in purge.forgettings()]
check("jana" not in names, f"with the backup really gone the viewer leaves the list ({names})")

db.set_settings({conversion.BACKUP_SETTING: json.dumps({"file": "jellyscope-20261201-101010-before-conversion.db",
                                                        "until": (date.today() + timedelta(days=9)).isoformat()}),
                 conversion.NOTICE_CLOSED_SETTING: ""})
real_isfile, real_is_file = os.path.isfile, Path.is_file
looked: list[str] = []


def watched(path: Any) -> None:
    if str(path).startswith(str(FOLDER)):
        looked.append(str(path))


os.path.isfile = lambda path: (watched(path), real_isfile(path))[1]
Path.is_file = lambda self, **k: (watched(self), real_is_file(self, **k))[1]    # type: ignore[method-assign]
if os.geteuid() != 0:
    FOLDER.parent.chmod(0)
try:
    pages = {address: admin.get(address).status_code for address in ("/history", "/library", "/account", "/settings?section=general")}
finally:
    FOLDER.parent.chmod(0o700)
    os.path.isfile, Path.is_file = real_isfile, real_is_file                    # type: ignore[method-assign]
check(set(pages.values()) == {200} and not looked,
      f"the stripe about the backup before the conversion does not make every page look into the folder ({pages}, {len(looked)} looks)")

print()
print("--- nothing in the folder is done on the web's event loop ---")
on_loop: list[str] = []
loop_thread = threading.get_ident()
real = {name: getattr(Path, name) for name in ("mkdir", "exists", "stat", "unlink", "chmod", "glob", "is_dir", "is_file", "replace", "touch")}


def noted(name: str) -> Any:
    def call(self: Path, *args: Any, **kwargs: Any) -> Any:
        if str(self).startswith(str(FOLDER)) and threading.get_ident() == loop_thread:
            on_loop.append(name)
        return real[name](self, *args, **kwargs)
    return call


db.set_setting("backup_keep", "1")
asyncio.run(tasks.backup_database())
for name in real:
    setattr(Path, name, noted(name))
try:
    made = asyncio.run(tasks.backup_database())
    forgotten = asyncio.run(tasks.backup_before_delete())
finally:
    for name, original in real.items():
        setattr(Path, name, original)
check(made["status"] == forgotten["status"] == "ok" and made["removed"] == 1 and not on_loop,
      f"a backup, its name, its rights and the rotation run in a thread ({made['status']}, deleted {made.get('removed')}, on the loop: {on_loop})")

print()
print(f"DONE - failures: {failures}")
sys.exit(1 if failures else 0)
