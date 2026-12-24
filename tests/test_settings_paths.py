# -*- coding: utf-8 -*-
"""A folder or a file in Settings the application may not enter never closes the page that could put it right.

The audit of 22 Dec 2026 (A2-01): `Path.is_dir()` and `is_file()` swallow only "it does not exist". A folder of another
user (a home folder is 0700; under the project's own systemd unit all of /home and /root), a network share that died,
a text of 300 characters pasted into the field - all of them raise. The value was saved first and read by the page
afterwards, so Settings -> Tasks and backups answered 500 from then on: no task to start, no backup to download or
restore, and the only field that would repair it was on that very page.

Run:
    .venv/bin/python tests/test_settings_paths.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))
sys.path.insert(0, str(PROJECT / "tests"))

_tmp = tempfile.mkdtemp()
os.environ["JELLYSCOPE_HOME"] = _tmp
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "paths.db")
os.environ["SECRET_KEY"] = "settings-paths-test-key-long-enough-01234"
os.environ["JELLYFIN_URL"] = "http://127.0.0.1:1"
os.environ["JELLYFIN_API_KEY"] = "test-key"

from _network import refuse_network  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from jellyscope import accounts, db, purge, tasks, web  # noqa: E402

failures = 0


def check(condition: bool, label: str) -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label}")
    if not condition:
        failures += 1


refuse_network()
db.init_db()
accounts.create("admin", "longpassword", is_admin=True)
admin = TestClient(web.app, raise_server_exceptions=False)
admin.post("/login", data={"username": "admin", "password": "longpassword"})

# The home folder of somebody else: it is there and may not be entered (root may enter anything - then only the long name).
LOCKED = Path(_tmp) / "home" / "petr"
LOCKED.mkdir(parents=True)
LOCKED.chmod(0)
TOO_LONG = "a" * 300
UNREACHABLE = {"a name of 300 characters": TOO_LONG}
if hasattr(os, "geteuid") and os.geteuid() != 0:
    UNREACHABLE["a folder of somebody else"] = str(LOCKED / "backups")
SECTION_OF = {"backup_path": "tasks", "pg_dump_path": "tasks", "ffprobe_path": "data"}
GOOD = str(Path(_tmp) / "backups")


def opens(section: str) -> int:
    return admin.get(f"/settings?section={section}").status_code


print("--- a stored path that cannot be reached: the section opens, a backup is simply not there ---")
for label, value in UNREACHABLE.items():
    for setting, section in SECTION_OF.items():
        db.set_settings({"backup_path": GOOD, "pg_dump_path": "", "ffprobe_path": "", setting: value})
        check(opens(section) == 200, f"{setting} = {label}: Settings -> {section} opens ({opens(section)})")
    db.set_settings({"backup_path": value, "pg_dump_path": "", "ffprobe_path": ""})
    name = "jellyscope-20261222-010203.db"
    answers = (admin.get(f"/settings/backup/download?name={name}").status_code,
               admin.post("/settings/backup/delete", data={"name": name}, follow_redirects=False).status_code,
               admin.post("/settings/backup/restore", data={"name": name}, follow_redirects=False).status_code)
    check(answers == (404, 303, 303), f"backup_path = {label}: download, delete and restore say it is not there ({answers})")
    check(tasks.available_pg_dumps(value) == tasks.available_pg_dumps(""), f"pg_dump at {label}: the ones on the machine are offered")
    with db.connect() as conn:
        conn.execute("DELETE FROM forgettings")
        conn.execute("INSERT INTO forgettings (user_id, name, session_count, forgotten_at, backup, status) VALUES ('u', 'Petr', 3, ?, ?, ?)",
                     (db.utcnow(), f"{value}/{name}", purge.IN_BIN))
        conn.commit()
    listed = purge.forgettings()
    check(len(listed) == 1 and not listed[0]["has_backup"], f"a forgotten viewer whose backup lies in {label} is listed without it ({listed})")

print("--- saving: a backup folder that cannot be used is refused at once, not found out at night ---")
db.set_settings({"backup_path": GOOD, "backup_keep": "7", "pg_dump_path": "", "ffprobe_path": "", "ui_language": "en"})
for label, value in UNREACHABLE.items():
    page = admin.post("/settings/tasks", data={"backup_path": value, "backup_keep": "12", "enabled_backup": "1"}).text
    check(db.get_setting("backup_path") == GOOD and "The backup folder was not changed" in page and value[:60] in page,
          f"{label}: the folder that works stays and the page says why ({db.get_setting('backup_path')[:40]})")
    check(db.get_setting("backup_keep") == "12" and db.get_setting("task_backup_enabled") == "1", f"{label}: the rest of the form is saved")
    db.set_setting("backup_keep", "7")
fresh = Path(_tmp) / "new" / "folder"
page = admin.post("/settings/tasks", data={"backup_path": f"  {fresh}  "}).text
check(db.get_setting("backup_path") == str(fresh) and fresh.is_dir() and not list(fresh.iterdir()) and "Task settings saved" in page,
      f"a new folder is saved, made and left empty ({db.get_setting('backup_path')})")
db.set_setting("backup_path", TOO_LONG)
page = admin.post("/settings/tasks", data={"backup_path": TOO_LONG, "backup_keep": "9"}).text
check(db.get_setting("backup_keep") == "9" and "was not changed" not in page, "a folder that did not change is not tried: the others can be saved")
admin.post("/settings/tasks", data={"backup_path": ""})
check(db.get_setting("backup_path") == "", "a cleared field still means no folder")

print("--- the Tasks form: what is not on the page is left alone ---")
# A page opened before an upgrade does not have the new task, and SQLite's page has no path to pg_dump.
for key in ("task_books_sync_enabled", "task_sync_enabled"):
    db.set_setting(key, "1")
db.set_setting("pg_dump_path", "/usr/lib/postgresql/17/bin/pg_dump")
admin.post("/settings/tasks", data={"enabled_sync": "1", "time_sync_h": "2", "time_sync_m": "5", "interval_sync": "24", "unit_sync": "hours",
                                    "time_tidy_h": "4", "time_tidy_m": "0", "interval_tidy": "24", "unit_tidy": "hours"})
check(db.get_setting("task_books_sync_enabled") == "1", "a task the page does not know stays on")
check(db.get_setting("task_sync_enabled") == "1" and db.get_setting("task_tidy_enabled") == "0",
      "a task on the page is switched by its box: ticked on, not ticked off")
check(db.get_setting("pg_dump_path") == "/usr/lib/postgresql/17/bin/pg_dump" and db.get_setting("backup_path") == "",
      f"the path to pg_dump stays when the form does not have it ({db.get_setting('pg_dump_path')!r})")
admin.post("/settings/tasks", data={"pg_dump_path": ""})
check(db.get_setting("pg_dump_path") == "", "...and a cleared one is cleared")

LOCKED.chmod(0o700)
print()
print(f"DONE - failures: {failures}")
sys.exit(1 if failures else 0)
