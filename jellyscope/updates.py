"""Watching for a new version by the releases on GitHub.

Three things worth knowing about it:

**By default it is off.** It is the only outgoing connection besides
Jellyfin (and downloading GeoLite2), and a person who hosts their own server
has the right to know where their application calls - and to decide whether
at all. It is turned on in Settings.

**It installs nothing.** It only says "1.2.0 is out, you have 1.1.0" and
links to the release page. Updating stays with `deploy/update.sh`, which can
download the new version and restart the service.

**It asks when its task runs** (once a day by default) or by the button, not on
every page load. The result is stored in the settings, so the pages only read
it from the database. GitHub's public API has a limit of 60 queries an hour
per address; one a day fits into it even if more applications were running.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import pathlib
import re
import shutil
import signal
import sys
import sysconfig
import tempfile
from collections.abc import AsyncIterator, Iterator
from typing import Any

from . import config, db, i18n

try:
    import fcntl
except ImportError:         # Windows has none: without this the whole app did not start there (1.9.5 to 1.10.2)
    fcntl = None            # type: ignore[assignment]

# The application's folder - it is updated from here and requirements.txt lies here.
ROOT = pathlib.Path(__file__).resolve().parent.parent

log = logging.getLogger("jellyscope.updates")

# The list of releases, newest first: whoever skipped a few is to see what all of them bring (one query).
RELEASES_API = "https://api.github.com/repos/SpeeDFireCZE/jellyscope/releases?per_page=30"
PAGE = "https://github.com/SpeeDFireCZE/jellyscope/releases/latest"
# The list of every release - where the window sends a person for the releases it leaves out.
RELEASES_PAGE = "https://github.com/SpeeDFireCZE/jellyscope/releases"

# Keys in the settings. The result is stored, so the network need not be
# asked on every page load.
# Turning on and the schedule are held by the task "Kontrola aktualizaci"
# (see tasks.py), so the key is its. Two places where the same is turned on
# are a trap: a person turns off one and the other keeps running.
ENABLED_KEY = "task_updates_enabled"
LAST_CHECK_KEY = "update_last_check"
FOUND_VERSION_KEY = "update_latest_version"
FOUND_URL_KEY = "update_latest_url"
# The releases newer than the running version, with their notes from GitHub (markdown), as JSON
# {"releases": [{"version", "url", "published_at", "body"}], "more": the newest version left out or ""} - see
# skipped_releases. They are
# shown in the window that opens by clicking the new version's marker: a person is to see what they install
# before they click it.
FOUND_NOTES_KEY = "update_latest_notes"
# How many translation files changed on `main` since the commit that runs.
# Translations from Weblate come by merging, not by releases, so the check by
# the version number never catches them - it is watched apart.
NEW_TRANSLATIONS_KEY = "update_translations_pending"

# Comparing commits on GitHub: what is on `main` and not with us yet.
COMPARE_URL = ("https://api.github.com/repos/SpeeDFireCZE/jellyscope"
               "/compare/{base}...main")
TRANSLATIONS_FOLDER = "jellyscope/translations/"

# A longer description nobody reads anyway, and a value belongs in the
# settings, not an article. We cut it.
MAX_NOTES = 20000
# More releases than that are on the release page; the window says so.
MAX_RELEASES = 20


def is_enabled() -> bool:
    return db.get_setting(ENABLED_KEY, "0") == "1"


def _version_number(text: Any) -> tuple[int, ...]:
    """A version as numbers, so it can be compared.

    "v1.2.10" -> (1, 2, 10). Versions cannot be compared as strings:
    "1.10.0" is less than "1.9.0" when taken character by character.
    Anything that is not a number (rc, beta) is dropped - it has no effect
    on the question "is anything newer out".
    """
    numbers = re.findall(r"\d+", str(text or ""))
    return tuple(int(c) for c in numbers[:4]) or (0,)


def is_newer(found: Any, own: Any) -> bool:
    """Is the found version newer than ours?"""
    return _version_number(found) > _version_number(own)


async def check() -> dict[str, Any]:
    """Asks GitHub for the releases: the newest one, and the notes of every one newer than the running version.

    When to ask is decided by the task's schedule and by the button.
    """
    from . import __version__

    import httpx

    try:
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.get(
                RELEASES_API, headers={"Accept": "application/vnd.github+json"})
            response.raise_for_status()
            listed = response.json()
        newest, _ = skipped_releases(listed, "0")
        if not newest:
            raise i18n.TranslatableError("GitHub lists no release.")
    except Exception as error:  # noqa: BLE001 - the network fails in many ways
        log.warning("the version check could not be made: %s", error)
        return {**state(), "status": "error", "message": i18n.error_text(error)}

    version = newest[0]["version"]
    skipped, left_out = skipped_releases(listed, __version__)
    await asyncio.to_thread(db.set_settings, {
        LAST_CHECK_KEY: db.utcnow(), FOUND_VERSION_KEY: version, FOUND_URL_KEY: newest[0]["url"],
        FOUND_NOTES_KEY: json.dumps({"releases": skipped, "more": left_out}, ensure_ascii=False)})

    if is_newer(version, __version__):
        log.info("a new version %s is available (running %s)", version, __version__)
        from .webhooks import sources as webhook_sources

        await asyncio.to_thread(webhook_sources.update_found, version, __version__)

    # Translations apart: they have no version number to tell them by.
    # When it fails, what was there stays - better than throwing away the
    # last known state because of one network outage.
    count = await _new_translations(client_factory=httpx.AsyncClient)
    if count is not None:
        await asyncio.to_thread(db.set_setting, NEW_TRANSLATIONS_KEY, str(count) if count else "")
        if count:
            log.info("new translations on GitHub: %s files", count)
    return {**state(), "status": "ok"}


async def _own_commit() -> str:
    """The commit the application runs from. Empty when it is not git."""
    if not (ROOT / ".git").is_dir():
        return ""
    result = await _git("rev-parse", "HEAD")
    if result["code"] != 0:
        return ""
    return result["output"].strip()


async def _new_translations(client_factory: Any) -> int | None:
    """How many translation files changed on `main` since our commit.

    None means "I do not know" - it is not git, GitHub does not know the
    commit (an own branch, say) or the network does not work. That differs
    from zero: zero says "nothing new", None says "do not ask me".

    Only files in the folder with translations count. A commit to the
    documentation or to the code has nothing to report here - a release is
    for that.
    """
    if why_no_update():
        return None
    commit = await _own_commit()
    if not commit:
        return None
    try:
        async with client_factory(timeout=20) as client:
            response = await client.get(
                COMPARE_URL.format(base=commit),
                headers={"Accept": "application/vnd.github+json"})
            if response.status_code == 404:
                # GitHub does not know our commit - an own branch, local work.
                return None
            response.raise_for_status()
            data = response.json()
    except Exception as error:  # noqa: BLE001 - the network fails in many ways
        log.warning("the comparison with GitHub failed: %s", error)
        return None
    return _translation_only_count(
        [str(entry.get("filename") or "") for entry in data.get("files") or []])


def _translation_only_count(files: list[str]) -> int:
    """How many of them are translations - but only when nothing else is there.

    Without a newer release the update takes `main` to its end. Were code lying there
    next to the translations (a release that has not come out yet - the tag
    is there, CI failed, the Release was not created), we would report "new
    translations" and a click would download that code too. So: anything
    outside the folder with translations means "wait for the release" and
    the translations are not reported at all.
    """
    translations = [s for s in files if s.startswith(TRANSLATIONS_FOLDER)]
    if len(translations) != len(files):
        if translations:
            log.info("main carries code alongside the translations; not reporting them, "
                     "they come with the release")
        return 0
    return len(translations)


def state() -> dict[str, Any]:
    """What we know about versions - without touching the network. This is what the pages read."""
    from . import __version__

    found = db.get_setting(FOUND_VERSION_KEY, "")
    releases, left_out = stored_releases()
    no_update_reason = why_no_update()
    return {
        "enabled": is_enabled(),
        "version": __version__,
        "found_one": found,
        "url": db.get_setting(FOUND_URL_KEY, "") or PAGE,
        "checked_at": db.get_setting(LAST_CHECK_KEY, ""),
        "is_newer": bool(found) and is_newer(found, __version__),
        # Translations that were added on `main` since our commit. They are
        # shown only when no new release is available - that includes them.
        "new_translations": int(db.get_setting(NEW_TRANSLATIONS_KEY, "") or 0),
        # The releases still newer than the running one (after an update the stored list holds older ones
        # until the next check), each with its notes as HTML; the date as stored (ISO), the template formats it.
        "releases": [{"version": r["version"], "url": r["url"] or PAGE, "date": r["published_at"][:10],
                      "html": notes_html(r["body"])} for r in releases if is_newer(r["version"], __version__)],
        # Some were left out - and they are still newer than the running version (not after an update past them).
        "more_releases": bool(left_out) and is_newer(left_out, __version__),
        "releases_page": RELEASES_PAGE,
        # Updating from the browser works only where there is something to
        # update from and where it makes sense. When not, instead of the
        # button it is said why - see why_no_update().
        "can_update": not no_update_reason,
        "no_update_reason": no_update_reason,
    }


def why_no_update() -> str:
    """Why updating from the browser does not work. Empty = it works.

    It returns a finished sentence, because "it does not work" without a
    reason sends a person looking for the fault on their side. Each of these
    cases has a different right answer, and it is to be said straight away.
    """
    from .config import load_config

    config = load_config()
    if config.demo_mode:
        return "This is a demo, so it cannot be updated."

    # We refuse only OUR image, not every container.
    #
    # In our image the application is part of a layer: `git pull` could pass
    # (when somebody built the image with .git too), but the change would
    # live until the next rebuild and then the old version would quietly
    # come back. That is worse than a button that does not work.
    #
    # In somebody else's container (LXC, a foreign image, Podman) the
    # application can be installed from git quite normally - and there
    # `git pull` works as anywhere else. There used to sit the message
    # "rebuild the image", which made no sense: that person has no such image.
    if config.our_image:
        # The image from Docker Hub (7 Dec 2026) has no git: there the update is a pull. The app cannot tell
        # which of the two it runs in, so it names both.
        return ("In a container the update is a new image: docker compose pull && docker compose up -d "
                "(the image from Docker Hub), or git pull && docker compose up -d --build (built from the source).")

    if not (ROOT / ".git").is_dir():
        return ("Updating from the browser only works where the app came "
                "from git. Otherwise deploy/update.sh is the way.")

    if shutil.which("git") is None:
        return ("There is no git where the app runs (a container over a folder cloned on the host, say), so it cannot "
                "update itself. Update it with deploy/update.sh where git is.")

    # An update writes the code (git) and the packages (pip). The systemd service of deploy/ may write only
    # into data/ (ProtectSystem=strict) - there git could not even fetch, and every click ended in "try again
    # in a moment" with the real cause nowhere in sight.
    packages = pathlib.Path(sysconfig.get_path("purelib"))
    if not all(os.access(folder, os.W_OK) for folder in (ROOT, ROOT / ".git", packages)):
        return ("The app may not write into its own folder here (a service allowed to write only into data/, "
                "say), so it cannot update itself. Update it with deploy/update.sh.")
    return ""


def skipped_releases(found: Any, running: str) -> tuple[list[dict[str, Any]], str]:
    """The releases of GitHub's list newer than `running`, newest first (by version, not by the list's order: a
    fix of an older line can come out later), and the newest version left out ("" when none was).

    Not a release: a draft, a pre-release, a tag without a number ("latest"), anything that is no object. At
    most MAX_RELEASES; the notes together at most MAX_NOTES - the newest is always there (its notes cut, as
    before), an older one only whole and only while the ones before it fit, so the list has no gaps.
    """
    candidates: dict[str, dict[str, Any]] = {}
    for item in found if isinstance(found, list) else []:
        if not isinstance(item, dict) or item.get("draft") or item.get("prerelease"):
            continue
        version = str(item.get("tag_name") or "").lstrip("vV")
        if not re.match(r"\d", version) or not is_newer(version, running) or version in candidates:
            continue
        url = str(item.get("html_url") or "")
        candidates[version] = {"version": version, "url": url if url.startswith("https://github.com/") else PAGE,
                               "published_at": str(item.get("published_at") or ""), "body": str(item.get("body") or "")}
    ordered = sorted(candidates.values(), key=lambda r: _version_number(r["version"]), reverse=True)
    kept: list[dict[str, Any]] = []
    total = 0
    for release in ordered[:MAX_RELEASES]:
        if kept and total + len(release["body"]) > MAX_NOTES:
            break
        kept.append(release if kept else {**release, "body": release["body"][:MAX_NOTES]})
        total += len(kept[-1]["body"])
    return kept, ordered[len(kept)]["version"] if len(kept) < len(ordered) else ""


def stored_releases() -> tuple[list[dict[str, Any]], str]:
    """The releases the last check stored, and the newest version left out ("" when none was). Anything that is not
    ours (nothing yet, broken JSON, the markdown a version before 1.9.0 stored) is none until the next check, never an
    error (state() runs on every page)."""
    data = db.get_json(FOUND_NOTES_KEY, {})
    if not isinstance(data.get("releases"), list):
        return [], ""
    releases = [{key: str(r.get(key) or "") for key in ("version", "url", "published_at", "body")}
                for r in data["releases"] if isinstance(r, dict)]
    left_out = data.get("more")
    return releases, left_out if isinstance(left_out, str) else ""


def notes_html(text: str) -> str:
    """The release description from markdown to HTML - see release_notes (escaped first, then the markdown
    GitHub release notes really use)."""
    from . import release_notes
    return release_notes.to_html(text)


# One update at a time (audit 14 Dec 2026, A5-03): a second click or a second administrator ran git and pip into the
# same environment while the first one was installing. The file lock is shared with deploy/update.sh, which takes the
# same file: the lock in the process alone let the script and the button run git and pip together (the final review).
_updating = asyncio.Lock()
ALREADY_UPDATING = "An update is running already. The page refreshes itself once it is done."
LOCK_FILE = config.BASE_DIR / "data" / "update.lock"


@contextlib.contextmanager
def _held_by_nobody_else() -> Iterator[bool]:
    """Takes LOCK_FILE for the block: True = taken, False = deploy/update.sh (or another process) holds it."""
    if fcntl is None:                 # Windows: no such locks, and no update.sh to meet
        yield True
        return
    try:
        LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
        handle = open(LOCK_FILE, "a")
    except OSError:
        yield True                    # no data folder to write into: nothing else could have taken it either
        return
    with handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        yield True


def is_running() -> bool:
    """Is an update running, here or in deploy/update.sh? A restart in the middle of it would start the app over
    half-installed packages (see web.settings.updates)."""
    if _updating.locked():
        return True
    with _held_by_nobody_else() as taken:
        return not taken


@contextlib.asynccontextmanager
async def not_during_an_update() -> AsyncIterator[None]:
    """Waits for a running update to end and lets none start meanwhile - for what replaces the process."""
    async with _updating:
        yield


async def update() -> dict[str, Any]:
    """See _update. A second call while one runs is refused (A5-03), here or in deploy/update.sh."""
    if _updating.locked():
        return {"status": "error", "message": ALREADY_UPDATING}
    async with _updating:
        with _held_by_nobody_else() as taken:
            if not taken:
                return {"status": "error", "message": ALREADY_UPDATING}
            return await _update()


# Why an update does not run. Each message names what is in the way, the first few of it, and the log names up to
# fifty: a bare "local changes" over a clean folder sent the owner looking for edits nobody made (20. 12. 2026).
CHANGED_FILES = ("Files in the app folder differ from the version that runs: {files}. The update does not run over local "
                 "changes, so I did not start it. (chmod) marks a file whose only change is its permissions. See them "
                 'on the server: git -C "{folder}" status')
OWN_COMMITS = ("The app folder has commits the new version does not contain: {commits}. The new version cannot simply "
               "follow them, so I did not start the update.")
FILES_IN_THE_WAY = ("Files the new version brings already lie in the app folder outside git: {files}. Move them away "
                    "and update again.")
GIT_FAILED = "Git could not check the app folder, so I did not run the update. Git says: {error}"
FETCH_FAILED = "The new version could not be downloaded, so nothing changed. Git says: {error}"
NO_SUCH_RELEASE = ("Release {version} is not in the repository this folder was cloned from, so there is nothing to update "
                   'to. See where it comes from: git -C "{folder}" remote -v')
NOT_WRITABLE = ("The app may not write into folders the new version changes: {files}. They belong to another account (an "
                "update run as root once, say). Give them back to the account the app runs as and update again.")
PACKAGES_LEFT = ("The update failed ({error}) and some packages may be the new version's already. Start the update again "
                 "once the cause is gone, before the app is restarted - or put the packages back on the server: "
                 '"{python}" -m pip install -r "{requirements}"')
NAMED_AT_MOST = 5       # names in a message; the rest is a count
NAME_AT_MOST = 120      # characters of one name in a message: it rides in the session cookie, which has about 4 KB
NAMES_JSON_AT_MOST = 1000   # bytes of all the names as JSON writes them into that cookie
LOGGED_AT_MOST = 50     # names in the log
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def _printable(name: str) -> str:
    """The name with each control character as "?". A file name can hold a line break or an escape sequence, and raw
    in the log it would forge a line or drive the terminal of whoever reads it (the security review of 1.10.1)."""
    return _CONTROL.sub("?", name)


def _json_size(text: str) -> int:
    """How long the text is in the session cookie: JSON writes a letter with an accent as six bytes, an emoji as twelve."""
    return len(json.dumps(text))


def _named(names: list[str], at_most: int = NAMED_AT_MOST, separator: str = ", ") -> str:
    """The first names for a message and the rest as a count: "a, b, c +4".

    Each name is printable and cut to NAME_AT_MOST characters, and all of them stay under NAMES_JSON_AT_MOST bytes of
    JSON: five long names with accents or emoji made a cookie of 5 to 10 KB, and a browser drops one over 4 KB, so the
    message would be lost (the security review of 1.10.1).
    """
    shown = [name if len(name) <= NAME_AT_MOST else name[:NAME_AT_MOST - 1] + "…"
             for name in map(_printable, names[:at_most])]
    while len(shown) > 1 and _json_size(separator.join(shown)) > NAMES_JSON_AT_MOST:
        shown.pop()
    text = separator.join(shown)
    if _json_size(text) > NAMES_JSON_AT_MOST:           # a single name is too long even alone
        while text and _json_size(text + "…") > NAMES_JSON_AT_MOST:
            text = text[:-1]
        text += "…"
    rest = len(names) - len(shown)
    return f"{text} +{rest}" if rest else text


def _git_failed(answer: dict[str, Any], message: str = GIT_FAILED) -> dict[str, Any]:
    """A git that could not work in the folder, in its own words, not as local changes. The message gets the line
    that says why - git's fatal: or error:, else the first that is no warning - and the log all git said."""
    said = (answer.get("errors") or answer.get("output") or "").strip()
    log.warning("update refused, git failed in %s (exit code %s): %s", ROOT, answer.get("code"), said[:2000])
    lines = [line.strip() for line in said.splitlines() if line.strip()]
    reason = next((line for line in lines if line.startswith(("fatal:", "error:"))),
                  next((line for line in lines if not line.startswith("warning:")), lines[0] if lines else ""))
    return {"status": "error", "message": message,
            "parameters": {"error": reason[:300] or f"exit code {answer.get('code')}"}}


def _changed_files(answer: str) -> list[str]:
    """The files in `git diff HEAD --no-renames --raw --numstat -z`. A file whose only change is its permissions gets
    "(chmod)": the usual change nobody made by hand (a copy, an editor, a share without the executable bit).

    Only the --raw records name files (":<old mode> <new mode> ...", then the path); the --numstat ones ("<added>\\t
    <deleted>\\t<path>") only tell whether a line changed. Anything else is not a file.
    """
    modes: dict[str, bool] = {}         # path -> its mode changed
    lines: dict[str, bool] = {}         # path -> a line changed (unknown = changed)
    tokens = iter(answer.split("\0"))
    for token in tokens:
        if token.startswith(":"):
            fields = token[1:].split()
            path = next(tokens, None)
            if path is not None:
                # Only a modified file (M) can have nothing but its permissions changed: an added or deleted empty
                # file has a new mode and no line too (the review of 20. 12. 2026).
                modes[path] = len(fields) >= 5 and fields[4] == "M" and fields[0] != fields[1]
        else:
            parts = token.split("\t", 2)
            if len(parts) == 3:
                lines[parts[2]] = parts[:2] != ["0", "0"]
    return [f"{path} (chmod)" if mode_changed and not lines.get(path, True) else path
            for path, mode_changed in modes.items()]


async def _local_changes() -> dict[str, Any] | None:
    """Tracked files that differ from the running version, staged or not: the update does not run over them.

    None = none. Otherwise the error naming them; a git that fails says so in its own words.
    """
    answer = await _git("diff", "HEAD", "--no-renames", "--raw", "--numstat", "-z")
    if answer["code"] != 0:
        return _git_failed(answer)
    files = _changed_files(answer["output"])
    if not files:
        return None
    log.warning("update refused, %d file(s) in %s differ from the running version: %s",
                len(files), ROOT, ", ".join(map(_printable, files[:LOGGED_AT_MOST])))
    return {"status": "error", "message": CHANGED_FILES, "parameters": {"files": _named(files), "folder": str(ROOT)}}


async def _update() -> dict[str, Any]:
    """Downloads the new version and installs the dependencies. Does not restart.

    Exactly two steps of `deploy/update.sh` are done - `git pull` and
    `pip install` - and before them a dry run of whether the new version's
    packages will install (`_package_check`). The caller asks for the
    restart itself (see web.settings._schedule_restart), because the
    application can replace its process and does not need a service manager
    for that.

    We do not make a backup here: either the daily task runs, or a person
    starts it with a button. Making it quietly on every update would mean a
    copy of the database nobody asked for.

    When there are own changes in the folder, the update is NOT done -
    `git pull` would either overwrite them or end with a conflict in the
    middle. We would rather say so.
    """
    reason = why_no_update()
    if reason:
        return {"status": "error", "message": reason}

    # Against HEAD: a staged change counts too (the final review of 14 Dec 2026) - `diff --quiet` saw only the rest.
    changed = await _local_changes()
    if changed:
        return changed

    # One fetch and a remembered commit. On it the translations and the
    # packages are checked and exactly that one is then downloaded
    # (`merge --ff-only <commit>`) - `git pull` would fetch again, and what
    # appeared on GitHub meanwhile would pass without the trial.
    fetched = await _git("fetch", "--quiet")
    if fetched["code"] != 0:
        return _git_failed(fetched, FETCH_FAILED)
    verified = await _target_commit()
    if isinstance(verified, dict):
        return verified

    # Without a new release out only translations may be downloaded. The
    # check guarded it already when comparing, but between the check (in the
    # morning) and the click (in the evening) main could have moved - so it
    # is checked again, on what would really be downloaded.
    if not state()["is_newer"]:
        extra = await _incoming_beyond_translations(verified)
        if extra is None:
            return {"status": "error",
                    "message": "Could not find out what the update would fetch. Try again in "
                               "a moment."}
        if extra:
            return {"status": "error",
                    "message": "GitHub has more than translations since "
                               "your version (code not yet released). "
                               "The update waits for the release."}

    # Whether the merge will go through, before anything is installed: the packages go first (A5-04), and a merge
    # failing after them left the old code with the new packages (the final review of 14 Dec 2026).
    blocked = await _merge_blocked(verified)
    if blocked:
        return blocked

    failed = await _package_check(verified)
    if failed:
        return failed

    # The packages of the new version first, from its own files, and only then the code (audit 14 Dec 2026, A5-04):
    # the code used to be merged first, and for the whole pip run (up to half an hour) the old process served the new
    # templates and scripts to everyone - the mix ends in errors. A failure now downloads nothing, this version keeps
    # running.
    failed = await _install_packages(verified)
    if failed:
        return await _packages_back(failed)

    pull = await _git("merge", "--ff-only", verified)
    if pull["code"] != 0:
        # Git writes the files one by one: a full disk leaves a half of the new version over the old one. Refused
        # ("Aborting"), it wrote nothing - and what it refused to write over is somebody's edit from the last minutes.
        if "aborting" not in pull.get("errors", "").lower():
            await _files_back(verified)
        return await _packages_back({"status": "error", "message": (pull.get("errors") or pull["output"]).strip()[-400:]})

    log.info("update downloaded: %s", pull["output"].strip().splitlines()[-1:])
    # What was just downloaded is no longer "new". Without this the message
    # about new translations would hang until the next check, even though
    # they are in the application already.
    await asyncio.to_thread(db.set_setting, NEW_TRANSLATIONS_KEY, "")
    return {"status": "ok", "output": pull["output"]}


async def _files_back(verified: str) -> None:
    """The folder as the running version has it, after a merge that failed half-way. Nothing of the person's can be
    lost: git looks for local changes and files in the way before it writes the first one, so what differs is its own."""
    added = await _git("diff", "--name-only", "--diff-filter=A", "-z", "HEAD", verified)
    for path in filter(None, added["output"].split("\0")) if added["code"] == 0 else ():
        with contextlib.suppress(OSError):
            (ROOT / path).unlink()
    back = await _git("reset", "--quiet", "--hard", "HEAD")
    if back["code"] != 0:
        log.warning("the app folder %s could not be put back after the failed update: %s", ROOT, back["errors"].strip()[:2000])


async def _packages_back(failed: dict[str, Any]) -> dict[str, Any]:
    """The running version's packages again, after an update that failed once pip had begun. pip replaces them one by
    one and a failure takes back only the last: the app went on, but its next start - a week later, with the machine -
    was over a mix nobody tested. Returns `failed`, or what the administrator has to do when they stay mixed."""
    requirements = ROOT / "requirements.txt"
    back = await _pip("-r", str(requirements))
    if back["code"] == 0:
        return failed
    log.warning("the packages could not be put back after the failed update: %s", back["output"].strip()[-2000:])
    cause = i18n.translate_with(failed["message"], None, **failed.get("parameters", {}))
    return {"status": "error", "message": PACKAGES_LEFT,
            "parameters": {"error": cause[-400:], "python": sys.executable, "requirements": str(requirements)}}


async def _merge_blocked(verified: str) -> dict[str, Any] | None:
    """Why `merge --ff-only <verified>` would fail, as the error naming it. None = it goes through.

    Own commits in the folder (not a fast-forward), folders the app may not write into, or untracked files where the
    new version adds files - git refuses to overwrite them. Only git's answer counts: a warning beside it is no file
    in the way (see _git).
    """
    ancestor = await _git("merge-base", "--is-ancestor", "HEAD", verified)
    if ancestor["code"] == 1:
        own = await _git("log", "--format=%h %s", f"{verified}..HEAD")
        if own["code"] != 0:
            return _git_failed(own)
        commits = [line.strip() for line in own["output"].splitlines() if line.strip()]
        log.warning("update refused, %d commit(s) in %s the new version does not contain: %s",
                    len(commits), ROOT, "; ".join(map(_printable, commits[:LOGGED_AT_MOST])))
        return {"status": "error", "message": OWN_COMMITS,
                "parameters": {"commits": _named(commits, at_most=3, separator="; ")}}
    if ancestor["code"] != 0:
        return _git_failed(ancestor)
    changed = await _git("diff", "--name-only", "--no-renames", "-z", "HEAD", verified)
    if changed["code"] != 0:
        return _git_failed(changed)
    closed = _not_writable(changed["output"].split("\0"))
    if closed:
        log.warning("update refused, the app may not write into %d folder(s) of %s: %s",
                    len(closed), ROOT, ", ".join(map(_printable, closed[:LOGGED_AT_MOST])))
        return {"status": "error", "message": NOT_WRITABLE, "parameters": {"files": _named(closed)}}
    added = await _git("diff", "--name-only", "--diff-filter=A", "-z", "HEAD", verified)
    if added["code"] != 0:
        return _git_failed(added)
    paths = [path for path in added["output"].split("\0") if path.strip()]
    if not paths:
        return None
    untracked = await _git("ls-files", "--others", "--exclude-standard", "-z", "--",
                           *(f":(literal){path}" for path in paths))
    if untracked["code"] != 0:
        return _git_failed(untracked)
    in_the_way = [path for path in untracked["output"].split("\0") if path.strip()]
    if not in_the_way:
        return None
    log.warning("update refused, %d file(s) the new version brings lie in %s outside git: %s",
                len(in_the_way), ROOT, ", ".join(map(_printable, in_the_way[:LOGGED_AT_MOST])))
    return {"status": "error", "message": FILES_IN_THE_WAY, "parameters": {"files": _named(in_the_way)}}


def _not_writable(paths: list[str]) -> list[str]:
    """The folders of the paths the app may not write into. Git replaces a file by a new one, so its folder decides, not
    the file; one that does not exist yet is made in the nearest one that does."""
    folders: dict[str, bool] = {}
    for path in filter(None, paths):
        folder = (ROOT / path).parent
        while not folder.is_dir():
            folder = folder.parent
        folders.setdefault(str(folder.relative_to(ROOT)), os.access(folder, os.W_OK | os.X_OK))
    return sorted(name for name, writable in folders.items() if not writable)


async def _install_packages(verified: str) -> dict[str, Any] | None:
    """Installs the verified commit's packages (requirements.txt, and the PostgreSQL driver where it is installed) -
    before its code is downloaded. None = done."""
    with tempfile.TemporaryDirectory() as folder:
        root = pathlib.Path(folder)
        source = root if await _materialise(verified, "requirements.txt", root) else ROOT
        pip = await _pip("-r", str(source / "requirements.txt"))
        if pip["code"] != 0:
            return _packages_error(pip["output"])
        # The PostgreSQL driver is not in requirements.txt (a platform without its packages must not fail every
        # update). Where it is installed, it goes to the version of requirements-postgres.txt, as with update.sh -
        # or it would stay at the one of the day of the installation for good. A failure leaves the installed one.
        if db.psycopg_available():
            driver_source = root if await _materialise(verified, "requirements-postgres.txt", root) else ROOT
            driver = await _pip("-r", str(driver_source / "requirements-postgres.txt"))
            if driver["code"] != 0:
                log.warning("the PostgreSQL driver could not be updated, the installed one keeps working")
    return None


async def _target_commit() -> str | dict[str, Any]:
    """The commit the update installs: the found release's tag when a newer release is out (audit 14 Dec 2026,
    A5-05 - @{u} is whatever main is now, possibly with code not released), otherwise @{u} (translations only,
    checked by the caller). An error saying why when it cannot be found: "try again in a moment" helps neither a
    folder standing on a tag nor one cloned from somewhere the release is not."""
    found = db.get_setting(FOUND_VERSION_KEY, "").strip()
    if state()["is_newer"] and re.fullmatch(r"[0-9]+(\.[0-9]+){1,3}", found):
        # --force: a release tag re-created upstream (to fix its subject) is taken over, a plain fetch refused to
        # clobber the local one and every update failed (the final review of 14 Dec 2026).
        fetched = await _git("fetch", "--tags", "--force", "--quiet")
        if fetched["code"] != 0:
            return _git_failed(fetched, FETCH_FAILED)
        for tag in (found, f"v{found}"):
            answer = await _git("rev-parse", "--verify", "--quiet", f"refs/tags/{tag}^{{commit}}")
            commit = answer["output"].strip()
            if answer["code"] == 0 and re.fullmatch(r"[0-9a-f]{7,64}", commit):
                return commit
        return {"status": "error", "message": NO_SUCH_RELEASE, "parameters": {"version": found, "folder": str(ROOT)}}
    followed = await _git("rev-parse", "@{u}")
    commit = followed["output"].strip()
    return commit if followed["code"] == 0 and re.fullmatch(r"[0-9a-f]{7,64}", commit) else _git_failed(followed)


def _python_error(required: str) -> dict[str, Any]:
    return {"status": "error",
            "message": "The new version needs Python {required} or newer, this server runs "
                       "{current}. Nothing was downloaded, this version keeps running. "
                       "Install Python {required} next to the current one (Ubuntu: sudo "
                       "apt install python{required} python{required}-venv), then run git "
                       "pull and bash deploy/install.sh in the app folder and restart the "
                       "service - the environment is built on the new Python and the "
                       "database and .env stay.",
            "parameters": {"required": required, "current": "%d.%d" % sys.version_info[:2]}}


def _packages_error(pip_output: str) -> dict[str, Any]:
    """The new version's packages do not install on this server - with the end of what pip says."""
    return {"status": "error",
            "message": "The packages of the new version cannot be installed on this server, so "
                       "nothing was downloaded and this version keeps running. What pip says: {output}",
            "parameters": {"output": pip_output.strip()[-400:]}}


# How many files the new version's requirements.txt may pull in through -r / -c -
# a safeguard against references in a circle.
MAX_EMBEDDED = 10


async def _materialise(verified: str, name: str, root: pathlib.Path) -> bool:
    """Writes `name` of the verified commit into the folder, with the files it refers to (-r base.txt,
    -c constraints.txt) - those from the new version too, otherwise pip would not find them there. False = the
    commit has no such file."""
    new = await _git("show", f"{verified}:{name}")
    if new["code"] != 0:
        return False
    (root / name).write_text(new["output"], encoding="utf-8")
    queue = [new["output"]]
    fetched: set[str] = set()
    while queue and len(fetched) < MAX_EMBEDDED:
        for path in re.findall(r"(?m)^\s*(?:-r|-c|--requirement|--constraint)[\s=]+(\S+)",
                               queue.pop()):
            path = pathlib.PurePosixPath(path).as_posix()
            if (path in fetched or path.startswith(("/", "..")) or "/../" in path
                    or "://" in path):
                continue
            fetched.add(path)
            embedded = await _git("show", f"{verified}:{path}")
            if embedded["code"] != 0:
                continue
            target = root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(embedded["output"], encoding="utf-8")
            queue.append(embedded["output"])
    return True


async def _package_check(verified: str) -> dict[str, Any] | None:
    """Will the new version's packages install on this server? None = yes.

    It is tried as a dry run (`pip install --dry-run`) with `requirements.txt`
    of the new version, still BEFORE downloading. The code used to be
    downloaded first and only pip found out it would not work - 1.8.1 needs
    Python 3.11 and on 3.10 the button ended with a message that did not show
    the cause. This way nothing is downloaded, this version keeps running and
    the message says what to do.

    When it cannot be checked (an old pip without --dry-run), nothing is held
    up - the update runs as before and pip reports a possible error itself.
    Without a change of `requirements.txt` or `constraints.txt` (the versions of
    what the packages pull in; only translations changed, say) nothing is
    tried - the packages are the same ones that already run.

    First the Python minimum from the new version's `deploy/python-minimum`:
    a clear message without deciphering pip's output. Everything is taken
    from the verified commit.
    """
    minimum = await _git("show", f"{verified}:deploy/python-minimum")
    required = minimum["output"].strip() if minimum["code"] == 0 else ""
    if re.fullmatch(r"3\.[0-9]{1,2}", required) and _version_number(required) > sys.version_info[:2]:
        return _python_error(required)
    if (await _git("diff", "--quiet", "HEAD", verified, "--", "requirements.txt", "constraints.txt"))["code"] == 0:
        return None
    with tempfile.TemporaryDirectory() as folder:
        root = pathlib.Path(folder)
        if not await _materialise(verified, "requirements.txt", root):
            return None
        trial = await _pip("--dry-run", "-r", str(root / "requirements.txt"))
    output = trial["output"]
    if trial["code"] == 0 or "no such option: --dry-run" in output:
        return None
    required = _required_python(output)
    if required:
        return _python_error(required)
    return _packages_error(output)


def _required_python(output: str) -> str:
    """Which Python the package that could not be installed wants. Empty = I do not know.

    The list "Ignored the following versions ... Requires-Python" is put
    together by pip for all packages at once and without their names. So only
    the requirement of the version that really failed is taken ("No matching
    distribution found for starlette==1.8.0"), and only when it wants a newer
    Python than the one running - otherwise the message would advise
    installing something that is already here.
    """
    wanted = [requirement
              for version in re.findall(r"No matching distribution found for [\w.\-\[\]]+==(\S+)", output)
              for requirement in re.findall(r"(?<![\w.])" + re.escape(version) + r" Requires-Python\s*>=\s*(3\.\d+)", output)
              if _version_number(requirement) > sys.version_info[:2]]
    return max(wanted, key=_version_number, default="")


async def _incoming_beyond_translations(verified: str) -> list[str] | None:
    """The files that downloading the verified commit would change and that are
    not translations. None = I do not know."""
    diff = await _git("diff", "--name-only", "HEAD", verified)
    if diff["code"] != 0:
        return None
    return [line.strip() for line in diff["output"].splitlines()
            if line.strip() and not line.strip().startswith(TRANSLATIONS_FOLDER)]


# How long one git command may take (a fetch from a GitHub that does not answer would otherwise hold the
# administrator's request for good) and one pip install (downloading, maybe building the packages).
GIT_TIMEOUT_SECONDS = 120
PIP_TIMEOUT_SECONDS = 1800


async def _git(*args: str) -> dict[str, Any]:
    """git in the app folder: `output` is its answer (stdout), `errors` what it said besides (stderr).

    Apart on purpose. A warning next to the answer - say that git may not read the HOME it was given, which supervisor
    leaves at /root for a program with user= - read as part of the answer made a file in the way of it, and the update
    refused "local changes" over a clean folder (the owner's server, 20. 12. 2026).
    """
    return await _run("git", "-C", str(ROOT), *args, apart=True)


async def _finish(process: asyncio.subprocess.Process, limit: float) -> tuple[bytes, bytes] | None:
    """The command's stdout and stderr (empty when not piped), waited for at most `limit` seconds. None = it took
    longer and was killed.

    Killed with what it started (git's helper for the network): left running, that one would keep the output
    open and the wait would not end. The commands run in a session of their own for that (start_new_session).
    """
    try:
        output, errors = await asyncio.wait_for(process.communicate(), timeout=limit)
    except TimeoutError:
        try:
            if hasattr(os, "killpg"):
                os.killpg(process.pid, signal.SIGKILL)
            else:
                process.kill()
        except ProcessLookupError:
            pass
        try:
            await asyncio.wait_for(process.wait(), timeout=10)
        except TimeoutError:
            pass
        return None
    return output or b"", errors or b""


async def _pip(*args: str) -> dict[str, Any]:
    """`pip install` with the Python the application runs on - one place for
    the dry run and for the real installation, so they check the same."""
    return await _run(sys.executable, "-m", "pip", "install", "--quiet", *args, limit=PIP_TIMEOUT_SECONDS)


async def _run(*command: str, limit: float | None = None, apart: bool = False) -> dict[str, Any]:
    """Runs a command in the app folder: {code, output, errors}. `output` is both its streams together, or with `apart`
    only its answer and `errors` the rest - in English then: _git_failed looks for fatal: and error:.

    At most `limit` seconds (GIT_TIMEOUT_SECONDS when not given); a command that takes longer is killed and
    ends as a failure.
    """
    wait = GIT_TIMEOUT_SECONDS if limit is None else limit
    process = await asyncio.create_subprocess_exec(
        *command,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE if apart else asyncio.subprocess.STDOUT,
        cwd=str(ROOT),
        # git never asks for a password: nobody is at a terminal to type it.
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0", **({"LC_ALL": "C"} if apart else {})},
        start_new_session=True,
    )
    finished = await _finish(process, wait)
    if finished is None:
        stopped = f"{pathlib.Path(command[0]).name} did not finish within {wait:g} s and was stopped."
        return {"code": process.returncode or -1, "output": "" if apart else stopped, "errors": stopped}
    output, errors = (stream.decode("utf-8", "replace") for stream in finished)
    return {"code": process.returncode, "output": output, "errors": errors}
