# -*- coding: utf-8 -*-
"""Restart Jellyscope reads .env and the time zone anew, as a restart of the service does.

DEPLOY.md says "Restart after every change (systemctl ..., or the Restart button in Settings)". The button replaces the
process by itself, and the new one inherited the old one's environment - with every value of the old .env written into
it, which a value of the file never overwrites. A leaked SECRET_KEY went on signing the cookies, SECURE_COOKIES stayed
off, and the page said the application had restarted (the audit of 22 Dec 2026, A2-02). The same for the time zone: one
chosen in Settings and cleared again stayed for good (A2-07).

Run:
    .venv/bin/python tests/test_restart_environment.py
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))
sys.path.insert(0, str(PROJECT / "tests"))

_tmp = tempfile.mkdtemp()
os.environ["JELLYSCOPE_HOME"] = _tmp
os.environ["JELLYFIN_URL"] = "http://127.0.0.1:1"
os.environ["JELLYFIN_API_KEY"] = "test-key"
# What a service configuration has set itself wins over .env, before the restart and after it.
os.environ["TZ"] = "Europe/Prague"
for name in ("SECRET_KEY", "SECURE_COOKIES", "FORWARDED_ALLOW_IPS", "DATABASE_PATH", "HOST", "PORT"):
    os.environ.pop(name, None)
ENV_FILE = Path(_tmp) / ".env"
CLEAN = {key: value for key, value in os.environ.items() if key != "TZ"}        # before .env is written into it
ENV_FILE.write_text("SECRET_KEY=first-key-first-key-first-key-first-key-1\nSECURE_COOKIES=\nTZ=Asia/Tokyo\n"
                    f"DATABASE_PATH={Path(_tmp) / 'restart.db'}\n", encoding="utf-8")

from _network import refuse_network  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from jellyscope import accounts, config, db, outage, web  # noqa: E402

failures = 0


def check(condition: bool, label: str) -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label}")
    if not condition:
        failures += 1


refuse_network()
db.init_db()
accounts.create("admin", "longpassword", is_admin=True)
handed_over: list[dict[str, str]] = []
real_execve, real_execv = os.execve, os.execv
os.execve = lambda path, arguments, environment: handed_over.append(dict(environment))      # type: ignore[assignment]
# Without an environment of its own the new process inherits this one. Stood in for as well: it would replace the test.
os.execv = lambda path, arguments: handed_over.append(dict(os.environ))                     # type: ignore[assignment]


def restart(press) -> dict[str, str]:  # noqa: ANN001
    """The environment the new process would get."""
    handed_over.clear()
    press()
    for _ in range(60):
        if handed_over:
            return handed_over[0]
        time.sleep(0.05)
    return {}


def read_by_a_new_process(environment: dict[str, str]) -> str:
    """What the new process has: SECRET_KEY, SECURE_COOKIES, TZ."""
    code = ("from jellyscope import config; import os; c = config.load_config();"
            " print(c.secret_key, c.secure_cookies, os.environ.get('TZ'))")
    return subprocess.run([sys.executable, "-c", code], cwd=PROJECT, env=environment, capture_output=True, text=True, check=False).stdout.strip()


print("--- the Restart button ---")
with TestClient(web.app, base_url="http://testserver") as admin:
    admin.post("/login", data={"username": "admin", "password": "longpassword"})
    check(config.load_config().secret_key.startswith("first-key"), "the running process has the first key of .env")
    ENV_FILE.write_text(ENV_FILE.read_text(encoding="utf-8").replace("first-key", "second-key").replace("SECURE_COOKIES=", "SECURE_COOKIES=1"),
                        encoding="utf-8")
    new = restart(lambda: admin.post("/settings/restart", follow_redirects=False))
    got = read_by_a_new_process(new)
    check(new != {} and got == "second-key-second-key-second-key-second-key-1 True Europe/Prague",
          f"the new process reads the new key and the secure cookies; the service's own zone wins ({got})")

    print("--- the time zone of Settings ---")
    at_start = os.environ.get("TZ")
    admin.post("/settings/language", data={"ui_language": "en", "app_timezone": "Asia/Tokyo"})
    check(os.environ["TZ"] == "Asia/Tokyo" and time.strftime("%z") == "+0900", f"a chosen zone holds at once ({time.strftime('%z')})")
    new = restart(lambda: admin.post("/settings/restart", follow_redirects=False))
    check(new.get("TZ") == "Europe/Prague", f"...and the new process does not inherit it: it reads it from Settings ({new.get('TZ')})")
    admin.post("/settings/language", data={"ui_language": "en", "app_timezone": ""})
    check(os.environ.get("TZ") == at_start and time.strftime("%z") in ("+0100", "+0200"),
          f"a cleared one is the server's again, at once ({os.environ.get('TZ')}, {time.strftime('%z')})")

print("--- the outage page: the database answers again ---")
with TestClient(outage.app("no database", recheck=lambda: True, every=0.05)) as client:
    new = restart(lambda: client.get("/"))
check(read_by_a_new_process(new).startswith("second-key"), f"it starts the application on the .env of that moment ({read_by_a_new_process(new)})")
os.execve, os.execv = real_execve, real_execv                                                 # type: ignore[assignment]

print("--- a zone that is only in .env ---")
code = ("import os, time; from jellyscope import config; config.load_config(); config.use_time_zone('Asia/Tokyo');"
        " a = time.strftime('%z'); config.use_time_zone(''); print(a, os.environ.get('TZ'), time.strftime('%z'))")
ENV_FILE.write_text("TZ=Europe/London\n", encoding="utf-8")
out = subprocess.run([sys.executable, "-c", code], cwd=PROJECT, env=CLEAN, capture_output=True, text=True, check=False)
check(out.stdout.startswith("+0900 Europe/London +0"), f"cleared, the one of .env holds again ({out.stdout.strip()} {out.stderr[-200:]})")
ENV_FILE.write_text("", encoding="utf-8")
out = subprocess.run([sys.executable, "-c", code], cwd=PROJECT, env=CLEAN, capture_output=True, text=True, check=False)
check(out.stdout.startswith("+0900 None "), f"without any, the system's ({out.stdout.strip()} {out.stderr[-200:]})")

print("--- a blank or a wrong value in .env ---")
# An empty value is documented as "the default" for the keys around them; HOST= opened the application to the network
# (an empty host is every interface) and PORT= ended the start with a traceback.
code = "from jellyscope import config; c = config.load_config(); print(c.host, c.port, c.database_path.name)"
for text, expected in (("HOST=\nPORT=\nDATABASE_PATH=\n", "127.0.0.1 8097 jellyscope.db"), ("HOST= \nPORT= 9000 \n", "127.0.0.1 9000 jellyscope.db")):
    ENV_FILE.write_text(text, encoding="utf-8")
    out = subprocess.run([sys.executable, "-c", code], cwd=PROJECT, env=CLEAN, capture_output=True, text=True, check=False)
    check(out.stdout.strip() == expected, f"{text!r}: the defaults ({out.stdout.strip()} {out.stderr[-120:]})")
for wrong in ("abc", "70000", "-1", "8097.5"):
    ENV_FILE.write_text(f"PORT={wrong}\n", encoding="utf-8")
    out = subprocess.run([sys.executable, "-c", code], cwd=PROJECT, env=CLEAN, capture_output=True, text=True, check=False)
    check(out.returncode == 1 and "PORT" in out.stderr and wrong in out.stderr and "Traceback" not in out.stderr,
          f"PORT={wrong}: the start ends with a sentence ({out.returncode}, {out.stderr.strip()[-160:]})")

print()
print(f"DONE - failures: {failures}")
sys.exit(1 if failures else 0)
