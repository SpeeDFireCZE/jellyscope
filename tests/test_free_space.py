# -*- coding: utf-8 -*-
r"""Where the free space on the disk comes from.

Originally `shutil.disk_usage` was asked about the disk where **Jellyscope** runs.
But the data tends to be elsewhere - on a NAS, on another machine, in another container -
and then a completely foreign disk was measured and the estimate "the space runs out in X days" spoke
about something else.

A Jellyfin that breaks down the disks says it itself (tests/test_disks.py). For an older one two sources, in this order:

1. **A capacity entered by hand.** For a library in the cloud only the administrator knows it.
2. **The disk under the application.** The original way; it holds only when the data lies here.

Run:
    .venv/bin/python tests/test_free_space.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))

_tmp = tempfile.mkdtemp()
os.environ["JELLYFIN_URL"] = "http://127.0.0.1:1"
os.environ["JELLYFIN_API_KEY"] = "test-key"
os.environ["JELLYSCOPE_HOME"] = _tmp
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "misto.db")
os.environ["SECRET_KEY"] = "testovaci-klic"
os.environ["JELLYSCOPE_DEMO"] = "0"

from jellyscope import db, scanner  # noqa: E402

failures = 0
GB = 1024 ** 3


def check(condition: bool, label: str, detail: str = "") -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label} {detail}")
    if not condition:
        failures += 1


db.init_db()

print("--- the order of the sources ---")


def add_item(number: int, size: int, path: str = "/data/filmy/f.mkv") -> None:
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO items (id, name, type, path, size_bytes, is_missing)"
            " VALUES (?,?, 'Movie', ?, ?, 0)",
            (f"i{number}", f"Film {number}", path, size))
        conn.commit()


for number in range(3):
    add_item(number, 100 * GB)          # the library has 300 GB

# 1) Without anything the disk under the application is used.
free_here = scanner._library_free_space()
check(db.get_setting(scanner.SOURCE_KEY, "") in ("disk", ""),
      f"without another source the disk under the application is read ({db.get_setting(scanner.SOURCE_KEY, '')})")

# 2) A capacity entered by hand beats it.
db.set_setting(scanner.CAPACITY_KEY, str(1000 * GB))
db.forget_settings()
free = scanner._library_free_space()
check(free == 700 * GB,
      f"the capacity minus the library = 1000 - 300 GB ({free / GB:.0f} GB)")
check(db.get_setting(scanner.SOURCE_KEY, "") == "manual", "and the source says so")

# A library bigger than the entered capacity must not give a negative space.
db.set_setting(scanner.CAPACITY_KEY, str(100 * GB))
db.forget_settings()
check(scanner._library_free_space() == 0,
      "a library bigger than the capacity means zero, not a negative number")

# Zero means "find it out yourself", not "zero bytes free".
db.set_setting(scanner.CAPACITY_KEY, "0")
db.forget_settings()
check(scanner._library_free_space() == free_here,
      "zero switches the manual value off and the disk under the application holds again")

print()
print("--- the page ---")
from fastapi.testclient import TestClient  # noqa: E402

from jellyscope import accounts  # noqa: E402
from jellyscope.web import app  # noqa: E402

accounts.create("admin", "longpassword", is_admin=True)
with TestClient(app) as client:
    client.post("/login", data={"username": "admin", "password": "longpassword"},
                follow_redirects=False)
    page = client.get("/settings?section=data")
    check(page.status_code == 200, "Data collection loads")
    check('name="library_capacity_gb"' in page.text, "and has a field for the capacity")

    client.post("/settings", follow_redirects=False, data={
        "tech_source": "jellyfin", "poll_interval": "10",
        "ffprobe_concurrency": "3", "path_mappings": "[]",
        "library_capacity_gb": "4000"})
    db.forget_settings()
    check(db.get_int_setting(scanner.CAPACITY_KEY, 0, 10 ** 18, 0) == 4000 * GB,
          "the entered GB are stored as bytes")
    html = client.get("/settings?section=data").text
    check('value="4000"' in html, "and come back into the form in GB again")

    # Nonsense is straightened, not stored.
    client.post("/settings", follow_redirects=False, data={
        "tech_source": "jellyfin", "poll_interval": "10",
        "ffprobe_concurrency": "3", "path_mappings": "[]",
        "library_capacity_gb": "-9"})
    db.forget_settings()
    check(db.get_int_setting(scanner.CAPACITY_KEY, 0, 10 ** 18, 0) == 0,
          "a negative capacity is straightened to zero")

    # Terabytes. Whoever has a thirty-terabyte array is not to write "30000".
    client.post("/settings", follow_redirects=False, data={
        "tech_source": "jellyfin", "poll_interval": "10",
        "ffprobe_concurrency": "3", "path_mappings": "[]",
        "library_capacity_gb": "30", "library_capacity_unit": "TB"})
    db.forget_settings()
    check(db.get_int_setting(scanner.CAPACITY_KEY, 0, 10 ** 18, 0) == 30 * 1024 ** 4,
          "the entered TB are stored as bytes")
    html = client.get("/settings?section=data").text
    check('value="30"' in html, "and come back into the form in TB again, not as 30720")
    check('<option value="TB" selected>' in html, "with the unit TB chosen")

    # A made-up unit is input from a form like any other - GB holds.
    client.post("/settings", follow_redirects=False, data={
        "tech_source": "jellyfin", "poll_interval": "10",
        "ffprobe_concurrency": "3", "path_mappings": "[]",
        "library_capacity_gb": "8", "library_capacity_unit": "PB"})
    db.forget_settings()
    check(db.get_int_setting(scanner.CAPACITY_KEY, 0, 10 ** 18, 0) == 8 * GB,
          "an unknown unit is taken as GB")

    # Settings from before did not know the unit. The stored bytes stay
    # stored bytes though - they must not become another capacity.
    db.set_setting(scanner.CAPACITY_KEY, str(20 * 1024 ** 4))
    db.set_setting("library_capacity_unit", "")
    db.forget_settings()
    html = client.get("/settings?section=data").text
    check('value="20"' in html and '<option value="TB" selected>' in html,
          "older settings without a unit show in TB")
    check(db.get_int_setting(scanner.CAPACITY_KEY, 0, 10 ** 18, 0) == 20 * 1024 ** 4,
          "and the value itself does not change meanwhile")

    # Clearing the number is the way back to "find out yourself". FastAPI makes an empty field its default
    # (None), the same as a form without the field - so the hidden fields are sent as the page renders them.
    import re  # noqa: E402

    html = client.get("/settings?section=data").text
    form = html[html.index('method="post" action="/settings"'):]
    form = form[:form.index("</form>")]
    hidden = dict(re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)"', form))
    response = client.post("/settings", follow_redirects=False, data={
        **hidden, "tech_source": "jellyfin", "poll_interval": "10",
        "ffprobe_concurrency": "3", "path_mappings": "[]",
        "library_capacity_gb": "", "library_capacity_unit": "TB"})
    db.forget_settings()
    check(response.status_code == 303 and db.get_int_setting(scanner.CAPACITY_KEY, 0, 10 ** 18, 0) == 0,
          f"a cleared capacity field goes back to automatic ({db.get_setting(scanner.CAPACITY_KEY, '')})")

print()
print("--- an older Jellyfin does not have the endpoint ---")
import asyncio  # noqa: E402

from jellyscope.jellyfin import JellyfinClient, JellyfinError  # noqa: E402


async def _try() -> dict:
    jf_client = JellyfinClient("http://127.0.0.1:1", "k")

    async def _fail(path, params=None):
        raise JellyfinError("404")

    jf_client._get = _fail                       # type: ignore[assignment]
    try:
        return await jf_client.storage()
    finally:
        await jf_client.close()


check(asyncio.run(_try()) == {},
      "a missing endpoint returns empty, not an exception - the sync goes on")

print()
print("DONE - failures:", failures)
sys.exit(1 if failures else 0)
