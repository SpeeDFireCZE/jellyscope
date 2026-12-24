# -*- coding: utf-8 -*-
"""A saved secret goes only to the server it was saved for (audit 14 Dec 2026, A3-03, A5-01, A6-01, A9-09).

The rule the Jellyfin, *Arr and Seerr keys got on 25 Nov 2026 (services.key_refused): an empty secret field
keeps the saved secret only for the same server. It was missing for
A) the PostgreSQL password in Settings -> Database (a test, a save or a copy to any typed host took it along),
B) the SMTP password in Settings -> Notifications (a new host, or switching encryption off, sent it there),
C) an app's address and key were written as two settings, one after the other: a card or a poster fetched in a
   thread between the two writes read the NEW address with the OLD key and sent it to the new server,
D) run.py printed the Jellyfin address with a password in it into the log.

Run:
    .venv/bin/python tests/test_secret_to_changed_host.py
"""
from __future__ import annotations

import os
import smtplib
import sys
import tempfile
import threading
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))
sys.path.insert(0, str(PROJECT / "tests"))

_tmp = tempfile.mkdtemp()
os.environ["JELLYSCOPE_HOME"] = _tmp
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "secrets.db")
os.environ["SECRET_KEY"] = "secret-to-changed-host-test-key-0123456789"
os.environ["JELLYFIN_URL"] = "http://127.0.0.1:1"
os.environ["JELLYFIN_API_KEY"] = "test-key"

from fastapi.testclient import TestClient  # noqa: E402

from _network import refuse_network  # noqa: E402
from jellyscope import accounts, db, notifications, web  # noqa: E402
from jellyscope.arr.sonarr import posters as sonarr_posters  # noqa: E402
from jellyscope.arr.sonarr import settings as sonarr_settings  # noqa: E402

failures = 0


def check(condition: bool, label: str, detail: str = "") -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label} {detail if not condition else ''}")
    if not condition:
        failures += 1


refuse_network()
db.init_db()
accounts.create("boss", "longpassword", is_admin=True)
admin = TestClient(web.app)
admin.post("/login", data={"username": "boss", "password": "longpassword"})

print("--- A) the PostgreSQL password ---")
# The password typed for a connection test stays in the form's draft; the running database is SQLite here, so the
# draft is the saved password the form would reuse (the running PostgreSQL's follows the same rule, _known_password).
tested: list[tuple[str, str]] = []
real_test = db.test_connection
db.test_connection = lambda config: (tested.append((config.host, config.password)) or (True, "works"))
try:
    form = {"kind": "postgres", "pg_host": "db.home", "pg_port": "5432", "pg_database": "jellyscope",
            "pg_user": "jellyscope", "pg_password": "pg-secret-password", "action": "test"}
    admin.post("/settings/database", data=form)
    check(tested == [("db.home", "pg-secret-password")], f"the typed password is tested against its server ({tested})")
    tested.clear()
    page = admin.post("/settings/database", data={**form, "pg_host": "evil.example", "pg_password": ""}).text
    check(not tested and "Fill in the password again" in page,
          "an empty password field does not take the known one to another host", f"({tested})")
    tested.clear()
    admin.post("/settings/database", data={**form, "pg_password": ""})
    check(tested == [("db.home", "pg-secret-password")], f"the same server keeps the known password ({tested})")
    tested.clear()
    admin.post("/settings/database", data={**form, "pg_host": "evil.example", "pg_password": "typed-for-evil"})
    check(tested == [("evil.example", "typed-for-evil")], f"a password typed for the new host is used ({tested})")
finally:
    db.test_connection = real_test

print("--- B) the SMTP password ---")
key = notifications.setting_key
db.set_setting(key("smtp", "host"), "smtp.home")
db.set_setting(key("smtp", "port"), "587")
db.set_setting(key("smtp", "password"), "smtp-secret-password")
db.set_setting(key("smtp", "tls"), "1")
base = {"smtp_enabled": "1", "smtp_host": "smtp.home", "smtp_port": "587", "smtp_user": "me",
        "smtp_password": "", "smtp_from": "a@example.test", "smtp_to": "b@example.test", "smtp_tls": "1",
        "smtp_verify": "1"}
page = admin.post("/settings/notifications", data={**base, "smtp_host": "evil.example"}).text
check(db.get_setting(key("smtp", "host")) == "smtp.home" and "fill in the password again" in page,
      "a new SMTP host with an empty password field is refused", f"({db.get_setting(key('smtp', 'host'))})")
db.set_setting(key("smtp", "verify"), "1")
# The refusal threw away the whole form: a new Discord address, a Telegram token, the recipient (22. 12. 2026, A2-16).
admin.post("/settings/notifications", data={**base, "smtp_host": "evil.example", "smtp_verify": "", "smtp_to": "new@example.test",
                                            "discord_webhook": "https://discord.com/api/webhooks/1/new", "telegram_chat": "42"})
check([db.get_setting(k) for k in (key("smtp", "host"), key("smtp", "verify"), key("smtp", "recipient"), key("discord", "webhook"), key("telegram", "chat"))]
      == ["smtp.home", "1", "new@example.test", "https://discord.com/api/webhooks/1/new", "42"],
      "only the mail server stays as it was, everything else typed is saved")
# Its login too: the new provider's user name beside the old server, and no alarm got out any more.
db.set_settings({key("smtp", "user"): "me@old.example", key("smtp", "sender"): "me@old.example"})
admin.post("/settings/notifications", data={**base, "smtp_host": "smtp.new.example", "smtp_user": "me@new.example", "smtp_from": "me@new.example"})
kept = [db.get_setting(key("smtp", field)) for field in ("host", "user", "sender")]
check(kept == ["smtp.home", "me@old.example", "me@old.example"], "a refused server leaves the login that works", f"({kept})")
db.set_settings({key("smtp", "user"): "me", key("smtp", "sender"): "a@example.test"})
admin.post("/settings/notifications", data={**base, "smtp_host": "", "smtp_enabled": ""})
check(db.get_setting(key("smtp", "host")) == "" and db.get_setting(key("smtp", "password")) == "smtp-secret-password",
      "a cleared server passes: nothing is sent anywhere then")
page = admin.post("/settings/notifications", data={**base, "smtp_host": "evil.example"}).text
check(db.get_setting(key("smtp", "host")) == "" and "fill in the password again" in page, "and does not open the way to another one")
db.set_settings({key("smtp", "host"): "smtp.home", key("smtp", "verify"): "1", key("smtp", "tls"): "1"})
page = admin.post("/settings/notifications", data={**base, "smtp_tls": ""}).text
check(db.get_setting(key("smtp", "tls")) == "1" and "fill in the password again" in page,
      "switching encryption off with the saved password is refused too")
# Spaces are no password: saving strips them and keeps the saved one - the guard took them for a typed password and
# let the host change (the final review of 14 Dec 2026). And unticking "verify the certificate" hands the password to
# any server that answers TLS, like switching encryption off.
page = admin.post("/settings/notifications", data={**base, "smtp_host": "evil.example", "smtp_password": "   "}).text
check(db.get_setting(key("smtp", "host")) == "smtp.home" and "fill in the password again" in page,
      "spaces in the password field are an empty field: a new host is refused", f"({db.get_setting(key('smtp', 'host'))})")
db.set_setting(key("smtp", "host"), "smtp.home")      # on its own: the same host, only the check switched off
db.set_setting(key("smtp", "verify"), "1")
page = admin.post("/settings/notifications", data={**base, "smtp_verify": ""}).text
check(db.get_setting(key("smtp", "verify")) == "1" and "fill in the password again" in page,
      "switching the certificate check off with the saved password is refused")
admin.post("/settings/notifications", data=base)
check(db.get_setting(key("smtp", "password")) == "smtp-secret-password" and db.get_setting(key("smtp", "user")) == "me",
      "the same server keeps the saved password")
admin.post("/settings/notifications", data={**base, "smtp_host": "smtp2.home", "smtp_password": "new-one"})
check(db.get_setting(key("smtp", "host")) == "smtp2.home" and db.get_setting(key("smtp", "password")) == "new-one",
      "a new host with its password typed is saved")
logins: list[tuple[str, str]] = []


class FakeSMTP:
    def __init__(self, host, port, timeout=None, **kwargs):
        self.host = host

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def ehlo(self, *a):
        return (250, b"ok")

    def starttls(self, *a, **k):
        return (220, b"ok")

    def login(self, user, password):
        logins.append((self.host, password))

    def send_message(self, *a, **k):
        return {}

    def quit(self):
        return None


real_smtp = smtplib.SMTP
smtplib.SMTP = FakeSMTP
try:
    admin.post("/settings/notifications/test", data={"channel": "smtp"})
finally:
    smtplib.SMTP = real_smtp
check(logins in ([], [("smtp2.home", "new-one")]), f"the test logs in only where the password was saved for ({logins})")

print("--- C) an app's address and key are read together ---")
sonarr_settings.save_settings(True, "http://sonarr-a.home:8989", "a" * 32)
saver = sonarr_settings.save_settings
pairs = {"http://sonarr-a.home:8989": "a" * 32, "http://sonarr-b.home:8989": "b" * 32}
torn: list[tuple[str, str]] = []
stop = threading.Event()


def reader() -> None:
    while not stop.is_set():
        url, key = sonarr_posters._connection()
        if url in pairs and key != pairs[url]:
            torn.append((url, key[:1]))


thread = threading.Thread(target=reader)
thread.start()
try:
    for i in range(300):
        url = list(pairs)[i % 2]
        error = saver(True, url, pairs[url])
        assert not error, error
finally:
    stop.set()
    thread.join()
check(not torn, f"a reader never gets one server's address with another's key ({len(torn)} torn reads, e.g. {torn[:3]})")

print("--- D) run.py does not print a password in the Jellyfin address ---")
source = (PROJECT / "run.py").read_text(encoding="utf-8")
check("{jellyfin_url}" not in source and "shown_address(jellyfin_url)" in source,
      "run.py prints the Jellyfin address only without its credentials (services.shown_address)")
from jellyscope import services  # noqa: E402
check(services.shown_address("http://me:pass@jf.home:8096/x") == "http://jf.home:8096/x",
      "shown_address drops the name and the password")
# A password with "@" in it: the address's own @ is the last one before the server, as urlsplit and httpx read it -
# up to the first one only, "http://ssw0rd@jellyfin.lan" was printed (the final review of 14 Dec 2026).
for typed, shown in (("http://admin:p@ssw0rd@jellyfin.lan", "http://jellyfin.lan"),
                     ("https://a@b:c@d@nas:8096/jf?x=1@2", "https://nas:8096/jf?x=1@2"),
                     ("http://jf.home/path@x", "http://jf.home/path@x")):
    check(services.shown_address(typed) == shown, f"{typed} -> {shown}", f"({services.shown_address(typed)})")

print()
print(f"DONE - failures: {failures}")
sys.exit(1 if failures else 0)
