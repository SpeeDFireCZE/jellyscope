# -*- coding: utf-8 -*-
r"""What the notifications tell, and when (the audit of 22 Dec 2026, A11).

* every disk by itself: while one was low, a second one running out told nobody - a disk full for good silenced the rest;
* a forecast that goes to and fro around the limit is one message, not one a day; a disk full to the brim has no "room again";
* a server that was off for the night: neither an alarm nor "collecting again" while Jellyfin starts;
* the weekly summary planned late in the evening, or for a day the server was off, still comes - once;
* a redirect is no delivery; an e-mail has its Date and Message-ID.

Run:
    .venv/bin/python tests/test_notification_states.py
"""
from __future__ import annotations

import asyncio
import email
import http.server
import json
import os
import shutil
import socketserver
import sys
import tempfile
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))

_tmp = tempfile.mkdtemp()
os.environ["JELLYSCOPE_HOME"] = _tmp
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "states.db")
os.environ["SECRET_KEY"] = "notification-states-key-0123456789abcdef"

from jellyscope import collector, db, notifications  # noqa: E402
from jellyscope.webhooks import watch  # noqa: E402

failures = 0


def check(condition: bool, label: str) -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label}")
    if not condition:
        failures += 1


db.init_db()
GB = 10**9
sent: list[tuple[str, str]] = []
deaf = False


async def keep(subject: str, text: str) -> None:
    if deaf:
        raise RuntimeError("the channel does not work")
    sent.append((subject.removeprefix("Jellyscope: "), text))


real_discord, notifications.SENDERS["discord"] = notifications.SENDERS["discord"], keep
db.set_settings({notifications.setting_key("discord", "enabled"): "1",
                 notifications.setting_key("discord", "webhook"): "https://discord.com/api/webhooks/1/x"})


def only(event: str) -> None:
    db.set_settings({notifications.event_key(name): str(int(name == event)) for name in notifications.EVENTS})
    sent.clear()


def run() -> list[tuple[str, str]]:
    """One run of the task: what it sent."""
    sent.clear()
    asyncio.run(notifications.check())
    return list(sent)


print("--- every disk by itself ---")
only("space")
DISKS: dict[str, dict[str, Any]] = {}
notifications.space_state = lambda: sorted(DISKS.values(), key=lambda disk: (disk["days"] is None, disk["days"] or 0))


def disk(key: str, days: int | None, free: int = 500) -> None:
    DISKS[key] = {"key": key, "disk": key.title(), "days": days, "free_bytes": free * GB, "per_day": 5 * GB if days else 0}


disk("films", 12)
disk("shows", 90)
check([subject for subject, _ in run()] == ["running out of space"], "the first one runs out: a message")
disk("shows", 3)
found = run()
check(len(found) == 1 and "Shows" in found[0][1] and "3" in found[0][1], f"a second one while the first still does: a message of its own ({found})")
check(not run(), "and then it is quiet")
disk("films", 400)
found = run()
check([subject for subject, _ in found] == ["enough space again"], f"the first has room again, the second does not: only the first is told ({found})")
db.set_setting(notifications.text_key("space_low", "body"), "{disk}/{days}/{free}/{per_day}/{threshold}")
deaf = True
disk("films", 5, 60)
result = asyncio.run(notifications.check())
deaf = False
check(result[0] == "error" and json.loads(db.get_setting("notify_state_space", "{}")).keys() == {"shows"}, "a message no channel took is not remembered")
found = run()
check([text for _, text in found] == ["Films/5/55.9 GB/4.7 GB/14"], f"the next run sends it, with the values of that disk ({found})")
db.set_setting(notifications.text_key("space_low", "body"), "")

print("--- to and fro around the limit; full to the brim ---")
DISKS.clear()
db.set_setting("notify_state_space", "ok")
messages = 0
for days in (15, 14, 15, 16, 14, 13, 18, 14):
    disk("films", days)
    messages += len(run())
check(messages == 1, f"eight days around 14: {messages} message(s)")
disk("films", None, 0)
check(not run(), "full, so it does not fill any more: no \"enough space again\"")
disk("films", None, 700)
check([subject for subject, _ in run()] == ["enough space again"], "it does not fill and has more room than then: told")

print("--- a state stored by 1.10.2 ---")
DISKS.clear()
disk("films", 12)
disk("shows", 9)
db.set_setting("notify_state_space", "bad")
found = run()
check(len(found) == 1 and "Films" in found[0][1], f"\"bad\" told of the disk that fills first, the other one is new ({found})")
db.set_setting("notify_state_space", "ok")
check(len(run()) == 2, "\"ok\" told of none")

print("--- the webhooks take the same list ---")
events: list[tuple[str, Any]] = []
real_emit, watch.delivery.emit = watch.delivery.emit, lambda event, data: events.append((event, data["disk"]))
DISKS.clear()
db.set_setting(watch._key("disk"), "")
asyncio.run(watch._disk(datetime.now()))
for days in (13, 16, 14, 17, 12):
    disk("films", days)
    asyncio.run(watch._disk(datetime.now()))
watch.delivery.emit = real_emit
check(events == [("jellyscope.disk.running_out", "Films")], f"to and fro is one event there too ({events})")

print("--- the server was off for the night ---")
only("collector")


def ago(minutes: float) -> str:
    return (datetime.now(UTC) - timedelta(minutes=minutes)).strftime(db.TIME_FORMAT)


def began(minutes: float) -> None:
    collector.started_at = (datetime.now(UTC) - timedelta(minutes=minutes)).replace(tzinfo=None)


db.set_settings({collector.LAST_POLL_KEY: ago(9 * 60), "notify_state_collector": "ok"})
collector.store_error(RuntimeError("Jellyfin does not answer"))
began(0.5)
check(not run(), "half a minute after the start nothing is known yet")
began(31)
check([subject for subject, _ in run()] == ["the collector is not collecting"], "after the set silence of its own it is an alarm")
began(1)
check(not run(), "restarted during the outage: not \"collecting again\"")
collector._note_poll()
check([subject for subject, _ in run()] == ["the collector is collecting again"], "that only once Jellyfin answered")
began(600)
db.set_setting(collector.LAST_POLL_KEY, ago(45))
check(len(run()) == 1, "a silence that began while it was running counts as before")
collector.started_at = None

print("--- the weekly summary ---")
db.set_settings({"notify_summary_day": "6", "notify_summary_time": "23:55", "notify_summary_sent": ""})
times, moment = [], datetime(2026, 12, 14, 0, 4)
while moment < datetime(2027, 1, 4):
    if notifications.summary_due(moment):
        times.append(moment)
        db.set_setting("notify_summary_sent", moment.date().isoformat())
    moment += timedelta(minutes=10)
check([t.strftime("%d.%m. %H:%M") for t in times] == ["14.12. 00:04", "21.12. 00:04", "28.12. 00:04"],
      f"Sunday 23:55 with a task every ten minutes: once a week, a few minutes later ({times})")
db.set_settings({"notify_summary_day": "0", "notify_summary_time": "09:00", "notify_summary_sent": "2026-12-14"})
check(notifications.summary_due(datetime(2026, 12, 22, 7, 0)), "the server was off on Monday: it comes on Tuesday morning")
check(not notifications.summary_due(datetime(2026, 12, 22, 9, 0)) and not notifications.summary_due(datetime(2026, 12, 24, 9, 0)), "but no later than a day")
check(not notifications.summary_due(datetime(2026, 12, 21, 8, 59)), "and never before its time")
db.set_setting("notify_summary_sent", "2026-12-22")
check(not notifications.summary_due(datetime(2026, 12, 22, 7, 10)) and notifications.summary_due(datetime(2026, 12, 28, 9, 0)),
      "sent late, it is not sent again, and the next one has its day")

print("--- a redirect is no delivery ---")


class Redirect(http.server.BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.send_response(301)
        self.send_header("Location", "https://discord.com/api/webhooks/1/secret-of-the-hook")
        self.end_headers()

    def log_message(self, *args: Any) -> None:
        pass


server = http.server.HTTPServer(("127.0.0.1", 0), Redirect)
threading.Thread(target=server.serve_forever, daemon=True).start()
notifications.SENDERS["discord"] = real_discord
db.set_setting(notifications.setting_key("discord", "webhook"), f"http://127.0.0.1:{server.server_port}/api/webhooks/1/x")
answer = asyncio.run(notifications.send("subject", "text"))[0]
server.shutdown()
check(not answer["ok"] and "301" in answer["error"] and "secret-of-the-hook" not in answer["error"], f"it is a failure that says why ({answer})")

print("--- an e-mail's headers ---")
mails: list[str] = []


class Mail(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        self.wfile.write(b"220 test\r\n")
        while line := self.rfile.readline():
            command = line[:4].upper()
            if command == b"DATA":
                self.wfile.write(b"354 go\r\n")
                body = b""
                while (row := self.rfile.readline()) != b".\r\n":
                    body += row
                mails.append(body.decode("utf-8", "replace"))
            self.wfile.write(b"221 bye\r\n" if command == b"QUIT" else b"250 ok\r\n")
            if command == b"QUIT":
                return


post = socketserver.TCPServer(("127.0.0.1", 0), Mail)
threading.Thread(target=post.serve_forever, daemon=True).start()
db.set_settings({notifications.setting_key("smtp", name): value for name, value in {
    "enabled": "1", "host": "127.0.0.1", "port": str(post.server_address[1]), "tls": "0",
    "sender": "Jellyscope <alarm@home.example>", "recipient": "me@example.invalid"}.items()})
answer = asyncio.run(notifications.send("subject", "text", only_channel="smtp"))
post.shutdown()
message = email.message_from_string(mails[0]) if mails else email.message_from_string("")
check(bool(message["Date"]) and str(message["Message-ID"]).endswith("@home.example>"), f"Date and Message-ID of the sender's domain ({list(message.items())[:5]} {answer})")

shutil.rmtree(_tmp, ignore_errors=True)
print()
print("DONE - failures:", failures)
sys.exit(1 if failures else 0)
