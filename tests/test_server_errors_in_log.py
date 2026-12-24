# -*- coding: utf-8 -*-
r"""The application's log holds what the server says (the audit of 22 Dec 2026, A11).

uvicorn does not hand its messages on to the root logger, so the traceback of a page that ended in "Internal Server
Error" and the reason why the port could not be opened were on the console only - not in data/logs/jellyscope.log, which
Settings -> Log shows and the bug report asks for. The real server is started here. And one message is one line: a line
break in a value made a line that looked like the application's own.

Run:
    .venv/bin/python tests/test_server_errors_in_log.py
"""
from __future__ import annotations

import logging
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))

_tmp = tempfile.mkdtemp()
os.environ["JELLYSCOPE_HOME"] = _tmp
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "server-errors.db")
os.environ["SECRET_KEY"] = "server-errors-test-key-0123456789abcdef"

failures = 0


def check(condition: bool, label: str) -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label}")
    if not condition:
        failures += 1


with socket.socket() as probe:
    probe.bind(("127.0.0.1", 0))
    PORT = probe.getsockname()[1]
LOG = Path(_tmp) / "data" / "logs" / "jellyscope.log"
# run.py with one more page, which falls.
launcher = Path(_tmp) / "launcher.py"
launcher.write_text(f"""
import sys
sys.path.insert(0, {str(PROJECT)!r})
import run
from jellyscope import web

def boom():
    raise ZeroDivisionError("the page fell")

web.app.add_api_route("/boom", boom)
raise SystemExit(run.main())
""", encoding="utf-8")
environment = {**os.environ, "HOST": "127.0.0.1", "PORT": str(PORT)}


def status(path: str) -> int:
    try:
        return urllib.request.urlopen(f"http://127.0.0.1:{PORT}{path}", timeout=10).status
    except urllib.error.HTTPError as error:
        return error.code
    except OSError:
        return 0


print("--- a page that ends in an error ---")
with open(Path(_tmp) / "console.txt", "w") as console:
    server = subprocess.Popen([sys.executable, str(launcher)], env=environment, cwd=PROJECT, stdout=console, stderr=subprocess.STDOUT)
    try:
        deadline = time.time() + 60
        while not status("/health") and time.time() < deadline and server.poll() is None:
            time.sleep(0.2)
        check(status("/boom") == 500, "the page answers 500")
        text, deadline = "", time.time() + 15               # the server writes it after the answer is out
        while "ZeroDivisionError" not in text and time.time() < deadline:
            time.sleep(0.1)
            text = LOG.read_text(encoding="utf-8") if LOG.exists() else ""
        check("ZeroDivisionError: the page fell" in text and "Traceback" in text, "its traceback is in the application's log")

        print("--- the port is taken ---")
        second = subprocess.run([sys.executable, str(launcher)], env=environment, cwd=PROJECT, capture_output=True, text=True, timeout=120)
        text = LOG.read_text(encoding="utf-8")
        check(second.returncode != 0 and "address already in use" in text, f"why a second copy did not start is in the log ({second.returncode})")
    finally:
        server.terminate()
        server.wait(timeout=60)

print("--- one message, one line ---")
from jellyscope import applog, db  # noqa: E402

db.init_db()
applog.setup()
forged = "2026-12-23 10:00:00,000 WARNING jellyscope.web: sign-in failed from 198.51.100.7"
source = logging.getLogger("jellyscope.web")
for separator in ("\n", "\r\n", " ", "\x85", "\x1b[2J\x0c"):
    source.warning("a title called %s is gone", f"x{separator}{forged}")
try:
    raise ValueError("first line\nsecond line")
except ValueError:
    source.exception("something fell")
lines = LOG.read_text(encoding="utf-8").splitlines()
check(not any(line.startswith(forged[:23]) for line in lines) and sum("a title called x " in line for line in lines) == 5,
      "a line break in a value (or a terminal's escape sequence) makes no line of its own")
check("\x1b" not in "\n".join(lines) and any(line.startswith("Traceback") for line in lines) and "second line" in lines,
      "a traceback keeps its lines")
with LOG.open("a", encoding="utf-8") as file:
    file.write(f"an old line {forged}\n")
shown = [line["text"] for line in applog.read_lines("jellyscope.log", 50, language="en")["lines"]]
check(shown[-1] == f"an old line {forged}", "the page takes a line for what ends with a line feed")

shutil.rmtree(_tmp, ignore_errors=True)
print()
print("DONE - failures:", failures)
sys.exit(1 if failures else 0)
