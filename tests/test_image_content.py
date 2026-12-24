# -*- coding: utf-8 -*-
r"""What the Docker image is made of, and how the application starts in it (the audit of 22 Dec 2026, A11).

.dockerignore lists what goes in, not what does not: the tests and the documentation went along, and so would a data
folder of another name (DATA_DIR), a copy of .env or a dump of the database lying in the folder the image is built from.
There is no Docker here, so its rules are read the way Docker reads them, the files they let through are copied into a
folder and the application is started from it.

The entrypoint hands the application a home of its own: with root's, PostgreSQL's library took the closed folder for an
error and gave up encryption.

Run:
    .venv/bin/python tests/test_image_content.py
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent

failures = 0


def check(condition: bool, label: str) -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label}")
    if not condition:
        failures += 1


def pattern(text: str) -> re.Pattern[str]:
    """A line of .dockerignore as Docker matches it: ** = any folders, * and ? never cross a slash."""
    parts = re.split(r"(\*\*/|\*\*|\*|\?)", text.strip("/"))
    return re.compile("".join({"**/": "(?:.*/)?", "**": ".*", "*": "[^/]*", "?": "[^/]"}.get(part, re.escape(part)) for part in parts))


RULES = [(line.startswith("!"), pattern(line.lstrip("!"))) for line in
         (raw.strip() for raw in (PROJECT / ".dockerignore").read_text(encoding="utf-8").splitlines()) if line and not line.startswith("#")]


def in_image(path: str) -> bool:
    """The last rule that matches the path, or a folder it is in, decides."""
    folders = ["/".join(path.split("/")[:n]) for n in range(1, path.count("/") + 2)]
    inside = True
    for exception, rule in RULES:
        if any(rule.fullmatch(part) for part in folders):
            inside = exception
    return inside


print("--- what goes in ---")
code = sorted(path.relative_to(PROJECT).as_posix() for path in (PROJECT / "jellyscope").rglob("*") if path.is_file() and "__pycache__" not in path.parts)
missing = [path for path in [*code, "run.py", "manage.py", "requirements.txt", "constraints.txt", "requirements-postgres.txt",
                             "deploy/docker-entrypoint.sh", "LICENSE"] if not in_image(path)]
check(len(code) > 300 and not missing, f"the whole application, its launcher and its licence ({len(code)} files, missing {missing[:5]})")
print("--- what does not ---")
extra = [path for path in ("tests/test_basics.py", "docs/images/a.png", "README.md", "CHANGELOG.md", "deploy/update.sh", ".git/config",
                           ".env", ".env.backup", ".env.example", "data/jellyscope.db", "data/secret_key", "my-data/secret_key", "my-data/jellyscope.db",
                           "dump.sql", "jellyscope.db", "backup.tar.gz", "docker-compose.override.yml", ".venv/bin/python",
                           "jellyscope/__pycache__/db.cpython-313.pyc", ".cache/pip/x") if in_image(path)]
check(not extra, f"neither tests and texts nor anybody's data and secrets ({extra})")

print("--- the application starts from what is in the image ---")
root = Path(tempfile.mkdtemp())
image, home = root / "app", root / "home"
for path in [*code, "run.py", "manage.py", "requirements.txt", "constraints.txt", "requirements-postgres.txt", "deploy/docker-entrypoint.sh", "LICENSE"]:
    if in_image(path):
        (image / path).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(PROJECT / path, image / path)
script = ("import sys, uvicorn\n"
          "def serve(app, **options):\n"
          "    from starlette.testclient import TestClient\n"
          "    from jellyscope import web\n"
          "    print('answer', TestClient(web.app).get('/setup').status_code)\n"
          "uvicorn.run = serve\nimport run\nsys.exit(run.main())")
environment = {**os.environ, "JELLYSCOPE_HOME": str(home), "DATABASE_PATH": "data/jellyscope.db", "SECRET_KEY": "image-content-key-0123456789abcdef-0123",
               "JELLYSCOPE_DOCKER": "1", "PYTHONDONTWRITEBYTECODE": "1"}
for demo in ("0", "1"):
    found = subprocess.run([sys.executable, "-c", script], cwd=image, env={**environment, "JELLYSCOPE_DEMO": demo, "JELLYSCOPE_HOME": str(home / demo)},
                           capture_output=True, text=True, timeout=180)
    check("answer 200" in found.stdout, f"{'the demo' if demo == '1' else 'it'} answers ({(found.stderr.strip().splitlines() or found.stdout.strip().splitlines() or ['-'])[-1][:200]})")
found = subprocess.run([sys.executable, "manage.py", "accounts"], cwd=image, env={**environment, "JELLYSCOPE_HOME": str(home / "0")}, capture_output=True, text=True, timeout=60)
check("No accounts" in found.stdout, "manage.py too")

print("--- the entrypoint's environment ---")
stubs = root / "stubs"
stubs.mkdir()
for name, body in {"id": "echo 0", "stat": "echo 10001", "mkdir": "exit 0", "setpriv": 'while [ "${1#--}" != "$1" ]; do shift; done\nexec "$@"'}.items():
    (stubs / name).write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    (stubs / name).chmod(0o755)
if shutil.which("sh"):
    found = subprocess.run(["sh", str(PROJECT / "deploy" / "docker-entrypoint.sh"), "sh", "-c", 'echo "HOME=$HOME KEY=$SECRET_KEY"'],
                           env={"PATH": f"{stubs}{os.pathsep}{os.environ['PATH']}", "HOME": "/root", "SECRET_KEY": "kept"}, capture_output=True, text=True)
    made = re.search(r"useradd --create-home --uid 10001 (\w+)", (PROJECT / "Dockerfile").read_text(encoding="utf-8"))
    check(bool(made) and found.stdout.strip() == f"HOME=/home/{made.group(1)} KEY=kept",
          f"the application gets the home of its own account, not root's, and the rest as it was ({found.stdout.strip() or found.stderr.strip()})")
else:
    print("SKIPPED  sh is missing")
for name in ("docker-compose.yml", "docker-compose.hub.yml"):
    text = (PROJECT / name).read_text(encoding="utf-8")
    check(re.search(r"logging:\n\s+driver: json-file\n\s+options:\n\s+max-size: \"\d+m\"\n\s+max-file: \"\d+\"", text) is not None,
          f"{name}: the log Docker keeps has an end")

shutil.rmtree(root, ignore_errors=True)
print()
print("DONE - failures:", failures)
sys.exit(1 if failures else 0)
