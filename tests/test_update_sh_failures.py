# -*- coding: utf-8 -*-
r"""deploy/update.sh where something is in its way, really run (the audit of 22 Dec 2026, A11).

* the packages cannot be installed (a full disk, no network): the code goes back too - it stayed new over the old
  packages, without a word, and the next run's "way back" led to the version that does not run;
* the files cannot be written whole (a full disk, a folder of another account): those written already go back;
* pg_dump older than the server: SKIP_BACKUP=1 works there as well, and no beginning of a dump is left as a backup;
* a dedicated account may not use sudo: the script says the old version still runs, instead of ending with sudo's error;
* a folder with a space in its name: every update from the eleventh backup on ended at the clean-up;
* a service that is up but answers nobody is not "Done";
* in the folder of a Docker installation it says how a container is updated;
* an environment without pip (the system upgraded, its Python with it) is found before anything is pulled.

Without bash and git the test is skipped.

Run:
    .venv/bin/python tests/test_update_sh_failures.py
"""
from __future__ import annotations

import json
import os
import shutil
import stat
import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT / "tests"))

failures = 0


def check(condition: bool, label: str) -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label}")
    if not condition:
        failures += 1


if not shutil.which("bash") or not shutil.which("git"):
    print("SKIPPED  bash or git is missing")
    print()
    print("DONE - failures: 0")
    sys.exit(0)

from _update_world import World  # noqa: E402

# The system service exists and is "active"; there is no user service.
ACTIVE = 'case "$*" in "--user cat"*) exit 1;; *"is-active"*) echo active;; esac\nexit 0\n'
POSTGRES = json.dumps({"kind": "postgres", "host": "h", "port": 5432, "user": "u", "password": "p", "database": "d"})


def last(text: str) -> str:
    return " / ".join(line.strip() for line in text.strip().splitlines()[-3:])[:260]


print("--- the packages of the new version cannot be installed ---")
world = World()
world.stub("systemctl", ACTIVE)
world.publish("v2", **{"requirements.txt": "new==2\n"})
before = world.head()
code, output = world.update_sh(FAKE_PIP_FAILS=f"-r {world.app}/requirements.txt")
check(code != 0 and world.head() == before and (world.app / "requirements.txt").read_text() == "old==1\n",
      f"the code goes back to the version that runs (code {code})")
check(f"The code is back at {before}" in output and "No space left" in output, f"and the script says so ({last(output)})")
check("before this passes" in output, "it warns when the old packages could not be put back either")
pip_log = (world.app / ".venv" / "bin" / "pip.log").read_text(encoding="utf-8").splitlines()
check(sum(call.endswith("/requirements.txt") for call in pip_log) == 2, f"it tried to put them back ({pip_log})")
world.stub("sudo", 'exec "$@"\n')
world.stub("sleep", "exit 0\n")
world.stub("curl", "printf 200\n")
code, output = world.update_sh()
check(code == 0 and world.head() != before and "Done." in output, f"the next run updates (code {code}: {last(output)})")
code, output = world.update_sh(FAKE_PIP_FAILS=f"-r {world.app}/requirements.txt")
check(code != 0 and "Run this update again" in output and "goes back" not in output and world.head() != before,
      f"with nothing new pulled there is nothing to put back ({last(output)})")
world.close()

print("--- the files cannot be written whole ---")
world = World()
world.publish("v2", **{"locked/a.txt": "v2\n"})
world.git("pull", "--quiet", where=world.app)
world.publish("v3", **{"locked/a.txt": "v3\n", "added.txt": "v3\n", "zz/added.txt": "v3\n"})
before = world.head()
(world.app / "mine.txt").write_text("mine", encoding="utf-8")
os.chmod(world.app / "locked", 0o555)
if os.access(world.app / "locked", os.W_OK):
    print("SKIPPED  the test runs as root, every folder is writable")
else:
    code, output = world.update_sh()
    left = world.git("status", "--porcelain", "--untracked-files=all", where=world.app).splitlines()
    check(code != 0 and world.head() == before and (world.app / "README").read_text() == "v2\n" and not [line for line in left if ".venv" not in line and "data/" not in line and "mine" not in line],
          f"the files written already are the running version's again, the added ones gone ({code}, {left})")
    check((world.app / "mine.txt").exists() and "as it was" in output and "locked" in output, f"and the script says so, after git's reason ({last(output)})")
os.chmod(world.app / "locked", 0o755)
(world.app / "added.txt").write_text("mine too", encoding="utf-8")
code, output = world.update_sh()
check(code != 0 and world.head() == before and (world.app / "added.txt").read_text() == "mine too", f"a file of one's own where the new version adds one stays ({last(output)})")
world.close()

print("--- pg_dump cannot make the backup ---")
world = World()
(world.app / "data").mkdir()
(world.app / "data" / "database.json").write_text(POSTGRES, encoding="utf-8")
world.stub("pg_dump", 'echo "-- a beginning"; echo "pg_dump: error: aborting because of server version mismatch" >&2; exit 1\n')
world.publish("v2")
before = world.head()
code, output = world.update_sh()
check(code != 0 and world.head() == before and "SKIP_BACKUP=1" in output, f"no backup, no update - and how to go on without one ({last(output)})")
code, output = world.update_sh(SKIP_BACKUP="1")
backups = world.app / "data" / "before-update"
check(code == 0 and world.head() != before, f"SKIP_BACKUP=1 updates (code {code})")
check(not list(backups.iterdir()), f"no beginning of a dump lies among the backups ({[path.name for path in backups.iterdir()]})")
world.stub("pg_dump", 'echo "-- the keys and the password hashes"\n')
code, output = world.update_sh()
modes = [stat.S_IMODE(path.stat().st_mode) for path in backups.iterdir()]
check(code == 0 and modes == [0o600], f"a dump is its owner's only, like the SQLite copy ({[oct(mode) for mode in modes]})")
world.close()

print("--- a dedicated account that may not use sudo ---")
world = World()
world.stub("systemctl", ACTIVE)
world.stub("sudo", 'printf "%s\\n" "$*" >> "$(dirname "$0")/asked"; echo "sudo: a password is required" >&2; exit 1\n')
world.publish("v2")
code, output = world.update_sh(SUDO_USER="petr")
check(code == 0 and "RUNS THE OLD VERSION" in output and "may not restart" in output and "sudo systemctl restart jellyscope" in output,
      f"it says the old version still runs and what to type (code {code}: {last(output)})")
check((world.stubs / "asked").read_text().startswith("-n "), "and asks for no password the account does not have")
world.close()

print("--- a folder with a space in its name ---")
world = World("my apps")
backups = world.app / "data" / "before-update"
backups.mkdir(parents=True)
for k in range(12):
    (backups / f"jellyscope-{k:02d}.db").write_bytes(b"x")
    os.utime(backups / f"jellyscope-{k:02d}.db", (1_700_000_000 + k * 60,) * 2)
world.publish("v2")
before = world.head()
code, output = world.update_sh()
kept = sorted(path.name for path in backups.iterdir())
check(code == 0 and world.head() != before and len(kept) == 10 and kept[0] == "jellyscope-02.db", f"it updates and keeps the ten newest ({code}, {kept[:2]})")
world.close()

print("--- the service is up, nobody answers ---")
world = World()
world.stub("systemctl", ACTIVE)
world.stub("sudo", 'exec "$@"\n')
world.stub("sleep", "exit 0\n")
world.stub("journalctl", 'echo "the log"\n')
world.stub("curl", 'printf "%s\\n" "${@: -1}" >> "$(dirname "$0")/asked"; printf 000; exit 7\n')
(world.app / ".env").write_text('PORT="8111"\nHOST=192.0.2.7\n', encoding="utf-8")
world.publish("v2")
before = world.head()
code, output = world.update_sh()
asked = (world.stubs / "asked").read_text().splitlines()
check(code != 0 and "nothing answers on http://192.0.2.7:8111" in output and "Done." not in output, f"it is not Done ({code}: {last(output)})")
check("The update failed" not in output and "may still be" in last(output), "nor a failure: a big database may still be being prepared, going back in the middle of it would be worse")
check(len(asked) > 5 and set(asked) == {"http://192.0.2.7:8111/setup"}, f"it waits a while, at the address of .env ({len(asked)}x {asked[:1]})")
check(f"reset --hard {before}" in output and output.index(f"reset --hard {before}") < output.rindex("pip install -r"),
      "the way back has the packages too, after the code")
world.close()

print("--- the folder of a Docker installation ---")
world = World()
shutil.rmtree(world.app / ".venv")
(world.app / "data").mkdir()
os.chmod(world.app / "data", 0o000)             # the container's: UID 10001, its owner only
code, output = world.update_sh()
os.chmod(world.app / "data", 0o755)
check(code != 0 and "docker compose up -d --build" in output, f"it says how a container is updated ({last(output)})")
world.close()

print("--- the environment has no pip any more ---")
world = World()
world.publish("v2")
before = world.head()
code, output = world.update_sh(FAKE_NO_PIP="1", FAKE_PIP_FAILS="install")
check(code != 0 and world.head() == before and "install.sh" in output, f"nothing is pulled, install.sh is named ({last(output)})")
world.close()

print()
print("DONE - failures:", failures)
sys.exit(1 if failures else 0)
