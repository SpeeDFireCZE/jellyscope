# -*- coding: utf-8 -*-
"""A small "server" (a bare git repository), its author's clone and an installation cloned from it - for the tests that
really update: test_update_failures.py (the Update button) and test_update_sh_*.py (deploy/update.sh).

Nothing goes to the network. `.venv/bin/python` of the installation is a shim: pip only writes down what it was asked, the
rest goes to the Python running the test; `stub` puts a pretended system tool (systemctl, sudo, pg_dump ...) before the real one."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
GIT = ["git", "-c", "user.name=test", "-c", "user.email=test@example.invalid", "-c", "core.autocrlf=false", "-c", "init.defaultBranch=main"]


class World:
    def __init__(self, folder: str = "app") -> None:
        self.root = Path(tempfile.mkdtemp(prefix="jellyscope-update-"))
        self.server, self.author, self.app = self.root / "server.git", self.root / "author", self.root / folder
        self.stubs = self.root / "stubs"
        self.stubs.mkdir()
        self.git("init", "--quiet", "--bare", str(self.server))
        self.git("clone", "--quiet", str(self.server), str(self.author))
        (self.author / "deploy").mkdir()
        for name in ("update.sh", "python-minimum"):
            (self.author / "deploy" / name).write_bytes((PROJECT / "deploy" / name).read_bytes())
        for name, text in {"run.py": "print('app')\n", "requirements.txt": "old==1\n", "requirements-postgres.txt": "", "README": "v1\n"}.items():
            (self.author / name).write_text(text, encoding="utf-8")
        self.commit("v1", "-u", "origin", "main")
        self.git("clone", "--quiet", "-c", "core.autocrlf=false", str(self.server), str(self.app))
        shim = self.app / ".venv" / "bin" / "python"
        shim.parent.mkdir(parents=True)
        shim.write_text("#!/bin/bash\n"
                        'if [[ "$1" == "-m" && "$2" == "pip" ]]; then\n'
                        '    printf "%s\\n" "$*" >> "$(dirname "$0")/pip.log"\n'
                        '    if [[ -n "${FAKE_PIP_FAILS:-}" && "$*" == *"$FAKE_PIP_FAILS"* ]]; then echo "ERROR: No space left on device" >&2; exit 1; fi\n'
                        "    exit 0\nfi\n"
                        'if [[ "$1" == "-c" && "$2" == *pip* && -n "${FAKE_NO_PIP:-}" ]]; then exit 1; fi\n'
                        'if [[ "$1" == "-c" && "$2" == "import psycopg" ]]; then exit 1; fi\n'
                        f'exec "{sys.executable}" "$@"\n', encoding="utf-8")
        shim.chmod(0o755)

    def git(self, *args: str, where: Path | None = None) -> str:
        command = GIT + (["-C", str(where)] if where else []) + list(args)
        return subprocess.run(command, capture_output=True, text=True, check=True).stdout.strip()

    def commit(self, message: str, *push: str) -> None:
        self.git("add", "-A", where=self.author)
        self.git("commit", "--quiet", "-m", message, where=self.author)
        self.git("push", "--quiet", *push, where=self.author)

    def publish(self, message: str, tag: str = "", **files: str) -> None:
        """A new version on the server: `files` (name -> content) and README; with `tag` a release."""
        for name, text in {"README": message + "\n", **files}.items():
            (self.author / name).parent.mkdir(parents=True, exist_ok=True)
            (self.author / name).write_text(text, encoding="utf-8")
        self.commit(message)
        if tag:
            self.git("tag", tag, where=self.author)
            self.git("push", "--quiet", "--tags", where=self.author)

    def head(self) -> str:
        return self.git("rev-parse", "--short", "HEAD", where=self.app)

    def stub(self, name: str, body: str) -> None:
        (self.stubs / name).write_text("#!/bin/bash\n" + body, encoding="utf-8")
        (self.stubs / name).chmod(0o755)

    def update_sh(self, **environment: str) -> tuple[int, str]:
        """deploy/update.sh of the installation really run: (exit code, everything it said)."""
        env = {key: value for key, value in os.environ.items() if not key.startswith(("JELLYSCOPE_UPDATE_", "SUDO_"))}
        env["PATH"] = f"{self.stubs}{os.pathsep}{env.get('PATH', '')}"
        env.update(environment)
        found = subprocess.run(["bash", str(self.app / "deploy" / "update.sh")], env=env, capture_output=True, timeout=180,
                               stdin=subprocess.DEVNULL)
        return found.returncode, (found.stdout + found.stderr).decode("utf-8", "replace")

    def close(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)
