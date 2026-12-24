# -*- coding: utf-8 -*-
r"""The notification of a failed backup (the owner's decision of 24 Dec 2026: only for who wants it).

A backup that stops being made used to be seen only in Settings -> Tasks - or on the day it was needed. Over real backups of
the backup task, only the channel is pretended:

A) off by default: a failed backup sends nothing, the switch is in Settings -> Notifications;
B) on: one message why it failed and when the last good one was made, nothing more until backups work again - then another;
C) the first failure without any good backup; one no channel took; a failure from before the switch was turned on;
D) copies made before deleting are not the backup; one interrupted by a restart is a failed one; nothing has run yet; a
   restored backup was made, though its own run is still going in it;
E) in the server's language, with a wording of one's own.

Run:
    .venv/bin/python tests/test_backup_notification.py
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

_tmp = tempfile.mkdtemp()
os.environ["JELLYSCOPE_HOME"] = _tmp
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "backups.db")
os.environ["SECRET_KEY"] = "backup-notification-key-0123456789abcdef"
os.environ["JELLYSCOPE_DEMO"] = "0"

from jellyscope import db, formatting, notifications, scanner, tasks  # noqa: E402

failures = 0


def check(condition: bool, label: str, detail: Any = "") -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label}{'' if condition else f' ({detail})'}")
    if not condition:
        failures += 1


db.init_db()
db.set_settings({"ui_language": "en", "app_timezone": "Europe/Prague"})
sent: list[tuple[str, str]] = []
deaf = False


async def keep(subject: str, text: str) -> None:
    if deaf:
        raise RuntimeError("the channel does not work")
    sent.append((subject.removeprefix("Jellyscope: "), text))


notifications.SENDERS["discord"] = keep
db.set_settings({notifications.setting_key("discord", "enabled"): "1",
                 notifications.setting_key("discord", "webhook"): "https://discord.com/api/webhooks/1/x"})

FOLDER = Path(_tmp) / "backups"
IN_THE_WAY = Path(_tmp) / "a-file"
IN_THE_WAY.write_text("no folder can be made under a file", encoding="utf-8")


def run() -> list[tuple[str, str]]:
    """One run of the task: what it sent."""
    sent.clear()
    asyncio.run(notifications.check())
    return list(sent)


def back_up(works: bool, reason: str = "") -> None:
    db.set_setting("backup_path", str(FOLDER if works else IN_THE_WAY / "backups"))
    result = asyncio.run(tasks.backup_database(reason))
    check(result["status"] == ("ok" if works else "error"), f"  (a {reason or 'nightly'} backup that {'works' if works else 'fails'})", result)


def forget() -> None:
    with db.connect() as conn:
        conn.execute("DELETE FROM scan_log")
    db.set_setting("notify_state_backup", "")


print("--- A) only for who wants it ---")
back_up(False)
check("backup" in notifications.EVENTS and not notifications.event_enabled("backup") and run() == [], "off by default: a failed backup sends nothing")

print("--- B) a failure and its end ---")
forget()
db.set_setting(notifications.event_key("backup"), "1")
check(run() == [], "no backup has run yet: nothing to tell")
back_up(True)
with db.connect() as conn:            # a week ago: the message names the last good one, not the oldest
    conn.execute("UPDATE scan_log SET started_at = '2026-01-01 02:00:00', finished_at = '2026-01-01 02:01:00' WHERE kind = 'backup'")
back_up(True)
good = db.query_value("SELECT finished_at FROM scan_log WHERE status = 'done' ORDER BY id DESC LIMIT 1")
check(run() == [], "a backup that worked is no news")
back_up(False)
found = run()
check([subject for subject, _ in found] == ["the backup failed"], "it failed: a message", found)
text = found[0][1] if found else ""
check("a-file" in text or "Not a directory" in text or "cannot be created" in text, "it says why", text)
check(formatting.datetime_human(good) in text and "1.1.2026" not in text, "and when the last good backup was made", [good, text])
back_up(False)
check(run() == [], "it failed again the next night: quiet, it was told")
scanner.start_task_log("backup")
check(run() == [], "while the next one runs nothing is said of it yet")
with db.connect() as conn:
    conn.execute("DELETE FROM scan_log WHERE status = 'running'")
back_up(True)
found = run()
check([subject for subject, _ in found] == ["backups work again"], "it works again: a message of its own", found)
check(run() == [], "and then quiet")

print("--- C) the first one, an undelivered one, one from before the switch ---")
forget()
back_up(False)
deaf = True
state, _message, _counts = asyncio.run(notifications.check())
deaf = False
check(state == "error", "no channel took it: the task says so", state)
found = run()
check(len(found) == 1 and "no good backup" in found[0][1], "the next run sends it, and says there is no good backup yet", found)
forget()
db.set_setting(notifications.event_key("backup"), "0")
back_up(False)
back_up(False)
run()
db.set_setting(notifications.event_key("backup"), "1")
check(len(run()) == 1 and run() == [], "a failure from before the switch was turned on: told once")
db.set_setting(notifications.event_key("backup"), "0")
run()
db.set_setting(notifications.event_key("backup"), "1")
check(run() == [], "turned off and on: nothing is told again")

print("--- D) what is no backup, and what is a failed one ---")
forget()
back_up(True)
db.set_setting("backup_path", str(IN_THE_WAY / "backups"))
asyncio.run(tasks.backup_database("before-delete"))
check(run() == [], "a copy that failed before deleting: the page that asked for it says so, this does not")
scanner.start_task_log("backup")
check(run() == [], "one that is running is not judged")
scanner.close_interrupted_task_logs()
found = run()
check([subject for subject, _ in found] == ["the backup failed"], "one cut short by a restart is a failed one", found)
# The backup is made while its own run is written as going on, so every backup has it so - and the start after a restore
# took it for one cut short: whoever had just restored the last backup read that it had not been made.
for reason, kind in (("", "backup"), ("before-delete", "backup-before-delete")):
    forget()
    back_up(True, reason)
    made = max(FOLDER.glob("jellyscope-*"), key=lambda path: path.stat().st_mtime_ns).name
    restored = tasks.restore_backup(made)
    db.forget_settings()
    scanner.close_interrupted_task_logs()
    last = scanner.last_scan(kind) or {}
    check(restored["status"] == "ok" and last.get("status") == "done" and last["finished_at"] and run() == [],
          f"a restored {reason or 'nightly'} backup is one that was made: nothing failed", [restored, last])

print("--- E) the language, own words, the page ---")
forget()
db.set_setting("ui_language", "cs")
db.forget_settings()
back_up(False)
found = run()
check(len(found) == 1 and found[0][0] == "záloha se nepovedla" and "Složku" in found[0][1] and "Dobrá záloha" in found[0][1],
      "in the server's language, the reason too", found)
forget()
db.set_setting(notifications.text_key("backup_failed", "body"), "{error} | {last} | {detail}")
back_up(True)
back_up(False)
found = run()
check(len(found) == 1 and found[0][1].count("|") == 2 and "{" not in found[0][1], "own words with every variable filled in", found)
names = {message.key: {name for name, _what, _example in message.variables} for message in notifications.MESSAGES}
check(names.get("backup_failed") == {"detail", "error", "last"}, "and the window tells about each of them", names.get("backup_failed"))

from fastapi.testclient import TestClient  # noqa: E402

from jellyscope import accounts, web  # noqa: E402

accounts.create("admin", "longpassword", is_admin=True)
client = TestClient(web.app)
client.post("/login", data={"username": "admin", "password": "longpassword"})


def ticked() -> bool:
    page = " ".join(client.get("/settings?section=notifications").text.split())
    check('name="event_backup"' in page, "  (the switch is on the page)")
    return 'name="event_backup" value="1" checked' in page


check(ticked(), "the page shows it on")
client.post("/settings/notifications/events", data={"event_collector": "1"})
check(not notifications.event_enabled("backup") and not ticked(), "unticked and saved: off")
client.post("/settings/notifications/events", data={"event_backup": "1"})
check(notifications.event_enabled("backup") and ticked(), "ticked and saved: on")
check("text_backup_failed_text" in client.get("/settings?section=notifications").text, "its wording can be changed like the others'")


# The task that checks is off until somebody switches it on: with an event ticked and a channel filled in, the page looked ready
# and no message ever went out.
def says_off() -> bool:
    return "the Notifications task is switched off" in client.get("/settings?section=notifications").text


db.set_setting("ui_language", "en")
db.set_setting(tasks.TASKS["notifications"].enabled_setting, "0")
check(says_off(), "an event is on and the task that checks is off: the page says that nothing goes out")
db.set_setting(tasks.TASKS["notifications"].enabled_setting, "1")
check(not says_off(), "with the task on it says nothing")
db.set_settings({tasks.TASKS["notifications"].enabled_setting: "0", notifications.event_key("backup"): "0"})
check(not says_off(), "nor when nobody asked for any message")

print()
print("DONE - failures:", failures)
sys.exit(1 if failures else 0)
