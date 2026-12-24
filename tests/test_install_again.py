# -*- coding: utf-8 -*-
r"""deploy/install.sh really run, twice (the audit of 22 Dec 2026, A11).

Its own head allows it ("can be run repeatedly") and update.sh sends people to it while the service runs. The smoke test
then started a second copy of the application over the same data - it deleted a backup being written - and took the
running service's answer for the new copy's. And where neither timedatectl nor /etc/timezone answers (Debian 13 without a
running systemd, a container), everybody's service got Europe/Prague.

pip only pretends (the packages are the ones running this test), nothing is installed into the system.

Run:
    .venv/bin/python tests/test_install_again.py
"""
from __future__ import annotations

import http.server
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent

failures = 0


def check(condition: bool, label: str) -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label}")
    if not condition:
        failures += 1


if not all(shutil.which(tool) for tool in ("bash", "curl", "python3")) or os.geteuid() == 0 or sys.version_info < (3, 11):
    print("SKIPPED  bash, curl or python3 is missing, or the test runs as root")
    print()
    print("DONE - failures: 0")
    sys.exit(0)

root = Path(tempfile.mkdtemp())
app, stubs = root / "app", root / "stubs"
shutil.copytree(PROJECT, app, ignore=shutil.ignore_patterns("tests", "docs", "data", ".git", ".venv", ".superpowers", "__pycache__", "*.ready", ".env"))
stubs.mkdir()


def stub(name: str, body: str) -> None:
    (stubs / name).write_text("#!/bin/bash\n" + body, encoding="utf-8")
    (stubs / name).chmod(0o755)


# The system's python3; `-m venv DIR` makes an environment that writes down what it runs.
stub("python3", f"""if [[ "$1" == "-m" && "$2" == "venv" ]]; then
    mkdir -p "$3/bin"
    printf '%s\\n' '#!/bin/bash' 'echo "$*" >> "$(dirname "$0")/calls"' 'if [[ "$1" == "-m" && "$2" == "pip" ]]; then exit 0; fi' \\
        'exec "{sys.executable}" "$@"' > "$3/bin/python"
    chmod +x "$3/bin/python"; exit 0
fi
exec "{sys.executable}" "$@"
""")
stub("timedatectl", "exit 1\n")
stub("cat", f'[[ "$*" == "/etc/timezone" ]] && exit 1\nexec "{shutil.which("cat")}" "$@"\n')
stub("readlink", "echo /usr/share/zoneinfo/America/New_York\n")
with socket.socket() as probe:
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
environment = {"PATH": f"{stubs}{os.pathsep}{os.environ['PATH']}", "HOME": str(root), "SKIP_FFMPEG": "1", "LANG": "C.UTF-8", "PORT": str(port)}


def install() -> tuple[int, str, list[str]]:
    """One run: (exit code, what it said, what the environment's Python was started with)."""
    calls = app / ".venv" / "bin" / "calls"
    calls.unlink(missing_ok=True)
    found = subprocess.run(["bash", str(app / "deploy" / "install.sh")], env=environment, capture_output=True, text=True, timeout=180, stdin=subprocess.DEVNULL)
    return found.returncode, found.stdout + found.stderr, calls.read_text(encoding="utf-8").splitlines() if calls.exists() else []


print("--- the first run ---")
code, output, calls = install()
check(code == 0 and f"the app started and answered on http://127.0.0.1:{port}" in output, f"it goes through, the application answers (code {code})")
check((app / ".env").stat().st_mode & 0o077 == 0 and f"PORT={port}" in (app / ".env").read_text(encoding="utf-8"), ".env is made, for its owner only")
ready = [(app / "deploy" / name).read_text(encoding="utf-8") for name in ("jellyscope.service.ready", "jellyscope.conf.ready")]
check("Environment=TZ=America/New_York" in ready[0] and 'TZ="America/New_York"' in ready[1], "the services get the zone of /etc/localtime")

print("--- again, the service runs ---")


class Service(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        self.send_response(503)                      # even one that only shows the outage page has the port
        self.end_headers()

    def log_message(self, *args: object) -> None:
        pass


service = http.server.HTTPServer(("127.0.0.1", port), Service)
threading.Thread(target=service.serve_forever, daemon=True).start()
code, output, calls = install()
service.shutdown()
service.server_close()
check(code == 0 and any(call.endswith("requirements.txt") for call in calls), f"it installs the packages again (code {code})")
check(not any("run.py" in call for call in calls), f"no second copy is started over the service's data ({calls[-2:]})")
check("the app runs already" in output and "restart its service" in output, "and it says so")

print("--- no zone to be found ---")
stub("readlink", "exit 1\n")
code, output, calls = install()
check(code == 0 and "Environment=TZ=UTC" in (app / "deploy" / "jellyscope.service.ready").read_text(encoding="utf-8"), f"UTC, not somebody's own zone (code {code})")

shutil.rmtree(root, ignore_errors=True)
print()
print("DONE - failures:", failures)
sys.exit(1 if failures else 0)
