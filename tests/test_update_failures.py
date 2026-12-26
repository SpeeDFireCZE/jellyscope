# -*- coding: utf-8 -*-
r"""The Update button when something fails, over a real git clone (the audit of 22 Dec 2026, A11).

* the application starts where Python has no fcntl (Windows, README): updates.py imported it and nothing ran - and where
  the output cannot write every character;
* no git on the machine is a reason not to update, not a 500 of the page and of the daily check;
* a fetch that fails says what git says - "try again in a moment" was all, on the page and in the log;
* folders of another account (an update run as root once) are found before anything changes;
* a merge or a pip failing half-way puts back the files and the packages; pip replaces packages one by one, so without
  it the application started over a mix the next time;
* Restart waits for a running update instead of starting the app over half-installed packages.

Run:
    .venv/bin/python tests/test_update_failures.py
"""
from __future__ import annotations

import asyncio
import logging
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))
sys.path.insert(0, str(PROJECT / "tests"))

_tmp = tempfile.mkdtemp()
os.environ["JELLYSCOPE_HOME"] = _tmp
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "update-failures.db")
os.environ["SECRET_KEY"] = "update-failures-test-key-0123456789abcdef"

failures = 0


def check(condition: bool, label: str) -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label}")
    if not condition:
        failures += 1


print("--- a system without the unix-only modules (Windows) ---")
code = ("import sys\nfor name in ('fcntl', 'pwd', 'grp', 'resource', 'termios'): sys.modules[name] = None\n"
        "import jellyscope.web\nfrom jellyscope import updates\nprint('imported', updates.is_running())")
found = subprocess.run([sys.executable, "-c", code], cwd=PROJECT, capture_output=True, text=True,
                       env={**os.environ, "JELLYSCOPE_HOME": str(Path(_tmp) / "windows")})
check("imported False" in found.stdout, f"the web app is imported without them ({(found.stderr.strip().splitlines() or ['yes'])[-1]})")

# An output that goes to a file or belongs to a service gets the encoding of the system's language on Windows. It knows no arrow
# and not every letter of a folder's name, and the first start ended with an error over its own first lines (GitHub's trial
# start on Windows, 26 Dec 2026).
home = Path(_tmp) / "Čeněk"
code = "import run, uvicorn\nuvicorn.run = lambda *a, **k: print('served')\nraise SystemExit(run.main())"
windows = {**os.environ, "JELLYSCOPE_HOME": str(home), "DATABASE_PATH": str(home / "j.db"), "JELLYFIN_URL": "", "JELLYFIN_API_KEY": "", "PYTHONIOENCODING": "cp1252"}
started = subprocess.run([sys.executable, "-c", code], cwd=PROJECT, capture_output=True, env=windows)
shown = started.stdout.decode("cp1252")
check(started.returncode == 0 and "served" in shown and "not set - fill it in under Settings -> Jellyfin" in shown and "j.db" in shown,
      f"a new installation starts with an output in cp1252 ({started.returncode} {(started.stderr.decode('cp1252').strip().splitlines() or [''])[-1]})")
with sqlite3.connect(home / "j.db") as conn:
    conn.execute("INSERT INTO accounts (username, password_hash, is_admin, created_at) VALUES ('Řehoř', '!', 0, '2026-01-01 00:00:00')")
conn.close()
listed = subprocess.run([sys.executable, "manage.py", "accounts"], cwd=PROJECT, capture_output=True, env=windows)
check(listed.returncode == 0 and b"eho" in listed.stdout, f"manage.py lists a name it cannot write there ({listed.returncode} {(listed.stderr.decode('cp1252').strip().splitlines() or [''])[-1]})")

if not shutil.which("git"):
    print("SKIPPED  git is missing")
    print()
    print("DONE - failures:", failures)
    sys.exit(1 if failures else 0)

from _update_world import World  # noqa: E402

from jellyscope import db, updates  # noqa: E402

db.init_db()
RELEASE = "99.0.0"
said: list[str] = []


class Keep(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        said.append(record.getMessage())


logging.getLogger("jellyscope.updates").addHandler(Keep())
logging.getLogger("jellyscope.updates").setLevel(logging.INFO)

real_reason, real_pip, real_git = updates.why_no_update, updates._pip, updates._git
installed: list[str] = []            # the requirements each `pip install` really installed, their first line
pip_fails: set[str] = set()          # the requirements that cannot be installed


async def pip(*args: str) -> dict[str, Any]:
    if "--dry-run" in args:
        return {"code": 0, "output": ""}
    wanted = Path(args[-1])
    if wanted.name == "requirements.txt":
        installed.append(wanted.read_text(encoding="utf-8").strip())
        if installed[-1] in pip_fails:
            return {"code": 1, "output": "ERROR: No space left on device"}
    return {"code": 0, "output": ""}


def installation(**changes: str) -> World:
    """An installation and a release to update to, the module turned to it."""
    world = World()
    world.publish("the release", RELEASE, **{"requirements.txt": "new==2\n", **changes})
    updates.ROOT, updates.LOCK_FILE = world.app, world.app / "data" / "update.lock"
    updates.why_no_update, updates._pip, updates._git = (lambda: ""), pip, real_git
    db.set_setting(updates.FOUND_VERSION_KEY, RELEASE)
    installed.clear()
    pip_fails.clear()
    said.clear()
    return world


def click() -> tuple[str, str]:
    """The button: (status, the message as the page shows it)."""
    result = asyncio.run(updates.update())
    return result["status"], result.get("message", "").format(**result["parameters"]) if result.get("parameters") else result.get("message", "")


print("--- no git where the app runs ---")
world = installation()
updates.why_no_update = real_reason
path = os.environ["PATH"]
os.environ["PATH"] = str(world.stubs)
reason = updates.why_no_update()
check("no git" in reason, f"it is a reason not to update ({reason!r})")
check(asyncio.run(updates._new_translations(client_factory=None)) is None, "the daily check does not ask it about the commit")
os.environ["PATH"] = path
world.close()

print("--- git cannot reach the server ---")
world = installation()
world.git("remote", "set-url", "origin", "https://127.0.0.1:1/x.git", where=world.app)
status, message = click()
check(status == "error" and "127.0.0.1" in message, f"the page says what git says ({message[:140]})")
check(any("127.0.0.1" in line for line in said), "and so does the log")
world.close()

print("--- the folder comes from somewhere the release is not; it stands on no branch ---")
world = installation()
db.set_setting(updates.FOUND_VERSION_KEY, "99.1.0")
status, message = click()
check(status == "error" and "99.1.0" in message and "remote -v" in message, f"the release is not there: {message[:120]}")
db.set_setting(updates.FOUND_VERSION_KEY, "")
world.git("checkout", "--quiet", "--detach", where=world.app)
status, message = click()
check(status == "error" and "HEAD" in message, f"no branch to take translations from: {message[:140]}")
world.close()

print("--- a folder the app may not write into ---")
world = installation(**{"jellyscope/a.py": "new\n"})
(world.app / "jellyscope").mkdir()
os.chmod(world.app / "jellyscope", 0o555)
if os.access(world.app / "jellyscope", os.W_OK):
    print("SKIPPED  the test runs as root, every folder is writable")
else:
    status, message = click()
    check(status == "error" and "jellyscope" in message and "another account" in message, f"it is named ({message[:110]})")
    check(not installed and (world.app / "README").read_text() == "v1\n", "and nothing was installed nor changed")
os.chmod(world.app / "jellyscope", 0o755)
world.close()

print("--- the merge fails half-way (a full disk) ---")
world = installation(**{"added.txt": "new\n"})
before = world.head()


async def half_merge(*args: str) -> dict[str, Any]:
    """Git on a full disk: a part of the files is the new version's, the commit stays."""
    if args[0] != "merge":
        return await real_git(*args)
    (world.app / "README").write_text("the release\n", encoding="utf-8")
    (world.app / "added.txt").write_text("new\n", encoding="utf-8")
    return {"code": 128, "output": "", "errors": "error: unable to write file run.py: No space left on device"}


updates._git = half_merge
status, message = click()
check(status == "error" and "No space left" in message, f"git's words are the message ({message})")
check((world.app / "README").read_text() == "v1\n" and not (world.app / "added.txt").exists() and world.head() == before
      and not world.git("status", "--porcelain", "--untracked-files=no", where=world.app), "the files are the running version's again, the added ones gone")
check(installed == ["new==2", "old==1"], f"and so are the packages ({installed})")
updates._git = real_git
status, message = click()
check(status == "ok" and (world.app / "README").read_text() == "the release\n", f"the next click updates ({status} {message})")
world.close()

print("--- somebody edits a file while the packages are being installed ---")
world = installation()


async def pip_and_an_edit(*args: str) -> dict[str, Any]:
    if "--dry-run" not in args and not installed:       # after the folder was checked, before the merge
        (world.app / "README").write_text("my edit\n", encoding="utf-8")
    return await pip(*args)


updates._pip = pip_and_an_edit
status, message = click()
check(status == "error" and "README" in message and (world.app / "README").read_text() == "my edit\n", f"git refuses to write over it, and it stays ({message[:120]!r})")
world.close()

print("--- pip fails half-way ---")
world = installation()
pip_fails.add("new==2")
status, message = click()
check(status == "error" and "nothing was downloaded" in message and "No space left" in message and installed == ["new==2", "old==1"],
      f"the running version's packages are installed again ({installed})")
pip_fails.add("old==1")
status, message = click()
check(status == "error" and "some packages may be" in message and str(world.app / "requirements.txt") in message and "No space left" in message,
      f"when even that fails, the page says so and what to run ({message[-150:]})")
check((world.app / "README").read_text() == "v1\n", "the code stays the running version's")
world.close()

print("--- Restart while the packages are being installed ---")
from starlette.requests import Request  # noqa: E402

from jellyscope.web.settings import updates as routes  # noqa: E402

world = installation()
events: list[str] = []


async def slow_pip(*args: str) -> dict[str, Any]:
    await asyncio.sleep(0.6)
    events.append("pip")
    return {"code": 0, "output": ""}


async def restart_meanwhile() -> dict[str, Any]:
    updates._pip = slow_pip
    routes.replace_process = lambda: events.append("restart")
    update = asyncio.create_task(updates.update())
    while not updates._updating.locked():
        await asyncio.sleep(0.01)
    session: dict[str, Any] = {}
    request = Request({"type": "http", "method": "POST", "path": "/settings/restart", "headers": [], "query_string": b"", "session": session})
    answer = await routes.settings_restart(request, {"username": "admin"})
    check("wait=restart" not in answer.headers["location"] and "already" in str(session), f"the button says an update is running ({session})")
    routes._schedule_restart()                  # what restarts without the button: another database, a restored backup
    result = await update
    await asyncio.sleep(1.4)
    return result


result = asyncio.run(restart_meanwhile())
check(result["status"] == "ok" and events.count("restart") == 1 and events[-1] == "restart", f"the restart comes after the last package ({events})")
world.close()

shutil.rmtree(_tmp, ignore_errors=True)
print()
print("DONE - failures:", failures)
sys.exit(1 if failures else 0)
