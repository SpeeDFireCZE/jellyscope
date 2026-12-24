# -*- coding: utf-8 -*-
r"""deploy/update.sh takes released versions, as the app's Update button does (the owner's decision of 24 Dec 2026).

Code that lies on the branch and is not released yet used to come with every run of the script, days before the release said
it was ready. Really run over a small "server" and an installation cloned from it (_update_world.World):

A) a release with code behind it: the folder ends on the release and hears how to take the rest;
B) translations behind a release come along, code does not - as with the button;
C) UNRELEASED=1 takes the branch as it is; a server without a release is followed as before;
D) a folder that is ahead of the last release (the script took the branch until now) is never moved back;
E) which tag is the newest release: by its numbers, only whole versions, only of this branch; one moved upstream counts;
F) Python is asked for by the version that comes, not by the branch.

Without bash and git the test is skipped.

Run:
    .venv/bin/python tests/test_update_sh_release.py
"""
from __future__ import annotations

import shutil
import sys

failures = 0


def check(condition: bool, label: str, detail: object = "") -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label}{'' if condition else f' ({detail})'}")
    if not condition:
        failures += 1


if not shutil.which("bash") or not shutil.which("git"):
    print("SKIPPED  bash or git is missing")
    print("DONE - failures: 0")
    sys.exit(0)

from _update_world import World  # noqa: E402

TRANSLATION = "jellyscope/translations/es.json"


def readme(world: World) -> str:
    return (world.app / "README").read_text(encoding="utf-8").strip()


def said(output: str) -> list[str]:
    """What the script said of the pulling - for a failed check."""
    return output.partition("Pulling the new version")[2].partition("Dependencies")[0].strip().splitlines()[:6]


print("--- A) a release with code behind it ---")
world = World()
world.publish("v1.1", tag="v1.1")
world.publish("code that is not released yet")
code, output = world.update_sh()
check(code == 0 and readme(world) == "v1.1", "the folder ends on the release, not on the branch", [code, readme(world), said(output)])
check("1.1" in output and "not released" in output and "UNRELEASED=1" in output, "it says that the branch has more and how to take it", said(output))
before = world.head()
code, output = world.update_sh()
check(code == 0 and world.head() == before and "newest release" in output, "run again: this is the newest release, nothing moves", [code, said(output)])
check("UNRELEASED=1" in output, "and it still says what waits on the branch", said(output))

print("--- the next release takes the folder on ---")
world.publish("v1.2", tag="v1.2")
code, output = world.update_sh()
check(code == 0 and readme(world) == "v1.2" and "UNRELEASED" not in output, "it comes, and nothing waits behind it", [readme(world), said(output)])
world.close()

print("--- B) translations behind a release ---")
world = World()
world.publish("v1.1", tag="v1.1")
world.publish("v1.1", **{TRANSLATION: '{"a": "b"}\n'})
code, output = world.update_sh()
check(code == 0 and readme(world) == "v1.1" and (world.app / TRANSLATION).is_file(), "they come with the release", [code, said(output)])
world.publish("v1.1", **{TRANSLATION: '{"a": "c"}\n'})
code, output = world.update_sh()
check(code == 0 and '"c"' in (world.app / TRANSLATION).read_text(encoding="utf-8") and "UNRELEASED" not in output,
      "and later ones to the same release too", [code, said(output)])
world.publish("v1.1", **{TRANSLATION: '{"a": "d"}\n', "run.py": "print('new')\n"})
before = world.head()
code, output = world.update_sh()
check(code == 0 and world.head() == before and "UNRELEASED=1" in output, "a translation with code beside it waits", [code, said(output)])
world.close()

print("--- C) the branch as it is ---")
world = World()
world.publish("v1.1", tag="v1.1")
world.publish("code that is not released yet")
code, output = world.update_sh(UNRELEASED="1")
check(code == 0 and readme(world) == "code that is not released yet", "UNRELEASED=1 takes the branch to its end", [code, said(output)])
world.close()
world = World()
world.publish("a fork that releases nothing")
code, output = world.update_sh()
check(code == 0 and readme(world) == "a fork that releases nothing" and "no release" in output,
      "a server without a single release is followed as before, and it is said", [code, said(output)])
world.close()

print("--- D) a folder ahead of the last release ---")
world = World()
world.publish("v1.1", tag="v1.1")
world.publish("code after 1.1")
world.git("pull", "--quiet", where=world.app)             # what the script did until now
before = world.head()
code, output = world.update_sh()
check(code == 0 and world.head() == before and readme(world) == "code after 1.1" and "UNRELEASED" not in output,
      "it stays where it is, nothing goes back - and nothing waits, it has it all", [code, said(output)])
world.publish("code after 1.1", **{TRANSLATION: '{"a": "b"}\n'})
code, output = world.update_sh()
check(code == 0 and (world.app / TRANSLATION).is_file() and "UNRELEASED" not in output, "translations on top of it come along", [code, said(output)])
world.publish("v1.2", tag="v1.2")
code, output = world.update_sh()
check(code == 0 and readme(world) == "v1.2", "the next release takes it on", [code, said(output)])
# A commit of the folder's own on top of the release: what it changed is not what waits on the server.
(world.app / "mine.txt").write_text("mine\n", encoding="utf-8")
world.git("add", "mine.txt", where=world.app)
world.git("commit", "--quiet", "-m", "my own change", where=world.app)
before = world.head()
code, output = world.update_sh()
check(code == 0 and world.head() == before and "UNRELEASED" not in output, "with a commit of its own it hears of no code that waits on the server", [code, said(output)])
world.close()

print("--- E) which tag is the newest release ---")
world = World()
world.publish("v1.9", tag="v1.9")
world.publish("1.10", tag="1.10")                         # a bare number, and ten is more than nine
world.publish("v2.0-beta", tag="v2.0-beta")
code, output = world.update_sh()
check(code == 0 and readme(world) == "1.10", "1.10 is more than v1.9, v2.0-beta is no release", [code, readme(world), said(output)])
# A tag of another branch: this folder follows main.
world.git("checkout", "--quiet", "-b", "other", where=world.author)
(world.author / "README").write_text("v9.0\n", encoding="utf-8")
world.commit("v9.0", "-u", "origin", "other")
world.git("tag", "v9.0", where=world.author)
world.git("push", "--quiet", "--tags", where=world.author)
world.git("checkout", "--quiet", "main", where=world.author)
before = world.head()
code, output = world.update_sh()
check(code == 0 and world.head() == before, "a release of another branch does not concern this folder", [code, said(output)])
# A release tag re-created upstream (to fix its subject, or because the first one was wrong).
world.publish("v3.0 the first try", tag="v3.0")
world.git("fetch", "--quiet", "--tags", where=world.app)
world.publish("v3.0 for good")
world.git("tag", "--force", "v3.0", where=world.author)
world.git("push", "--quiet", "--force", "--tags", where=world.author)
code, output = world.update_sh()
check(code == 0 and readme(world) == "v3.0 for good", "a tag moved on the server is taken over", [code, readme(world), said(output)])
world.close()

print("--- F) the Python the release asks for ---")
world = World()
world.publish("v1.1", tag="v1.1")
world.publish("code that will want more", **{"deploy/python-minimum": "3.99\n"})
code, output = world.update_sh()
check(code == 0 and readme(world) == "v1.1", "what is not released yet refuses nobody's Python", [code, said(output)])
world.publish("v1.2", tag="v1.2")
before = world.head()
code, output = world.update_sh()
check(code != 0 and "3.99" in output and world.head() == before, "a release that wants it stops before anything is pulled", [code, said(output)])
world.close()

print()
print("DONE - failures:", failures)
sys.exit(1 if failures else 0)
