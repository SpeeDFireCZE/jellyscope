# -*- coding: utf-8 -*-
r"""An import survives odd records, big files and a plugin that is not the plugin (the audit of 22 Dec 2026).

* A4-24: a time at the edge of the calendar, a list where a name belongs or JSON nested too deep ended the import of the
  whole file with an error page.
* A4-13: a Jellystat backup of 190 MB took up to 2.3 GB of memory: every record carries the streams of its file, which
  nothing reads, and one emoji makes Python keep four bytes for every letter of the text.
* A4-27: a redirect, a proxy's sign-in page or a refused key were the plugin's fault ("a version mismatch"), or the plugin
  "answered".

Run:
    .venv/bin/python tests/test_import_odd_files.py
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import tempfile
import tracemalloc
from pathlib import Path
from typing import Any

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))
sys.path.insert(0, str(PROJECT / "tests"))

_tmp = tempfile.mkdtemp()
os.environ["JELLYSCOPE_HOME"] = _tmp
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "odd-files.db")
os.environ["SECRET_KEY"] = "import-odd-files-test-key-long-enough"
os.environ["JELLYFIN_URL"] = "http://jellyfin.test"
os.environ["JELLYFIN_API_KEY"] = "test-key-0123456789"
os.environ["UI_LANGUAGE"] = "en"

import httpx  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from _jellyfin import Jellyfin, rows  # noqa: E402
from jellyscope import accounts, db, importers, scanner, web  # noqa: E402

failures = 0


def check(condition: bool, label: str) -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label}")
    if not condition:
        failures += 1


db.init_db()
db.set_setting("ui_language", "en")
server = Jellyfin().install()
accounts.create("admin", "longpassword", is_admin=True)
admin = TestClient(web.app, raise_server_exceptions=False)
admin.post("/login", data={"username": "admin", "password": "longpassword"})
HEAD = "DateCreated\tUserId\tItemId\tItemType\tItemName\tPlaybackMethod\tClientName\tDeviceName\tPlayDuration\n"
GOOD = "2026-01-05 19:00:00"


def tsv(*times: str) -> bytes:
    return (HEAD + "\n".join(f"{when}\tu1\tfilm{n}\tMovie\tFilm {n}\tDirectPlay\tWeb\tPC\t3600" for n, when in enumerate(times))).encode()


def jellystat(*records: Any) -> bytes:
    return json.dumps([{"jf_playback_activity": list(records)}]).encode()


def record(number: int, when: str = GOOD, **changes: Any) -> dict[str, Any]:
    return {"Id": str(number), "UserId": "u1", "NowPlayingItemId": f"film{number}", "NowPlayingItemName": f"Film {number}", "PlaybackDuration": 3600,
            "ActivityDateInserted": when, **changes}


def through_the_page(content: bytes, form: str) -> tuple[int, list[str], str]:
    """The answer of the page, the starts of what was stored, and what the page then says."""
    with db.connect() as conn:
        conn.execute("DELETE FROM playback")
    answer = admin.post(f"/settings/import/{form}", files={"backup": ("backup", content)}, data={"min_seconds": "60"}, follow_redirects=False)
    text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", admin.get(answer.headers.get("location", "/settings?section=import")).text)) if answer.status_code == 303 else ""
    return answer.status_code, [str(row[0]) for row in rows("SELECT started_at FROM playback ORDER BY id")], text


print("--- a time nobody could have played at ---")
for bad in ("9999-12-31 23:59:59", "0001-01-01T00:00:00+02:00", "0001-01-01 00:00:00", "2126-01-05 19:00:00", "nonsense"):
    status, stored, _ = through_the_page(tsv(GOOD, bad), "playback-reporting-file")
    check(status == 303 and stored == [GOOD], f"{bad}: the good record is stored, that one is not ({status}, {stored})")
status, stored, _ = through_the_page(jellystat(record(1), record(2, "9999-12-31T23:59:59Z"), record(3, "0001-01-01T00:00:00Z")), "jellystat")
check(status == 303 and stored == [GOOD], f"the same in a Jellystat backup ({status}, {stored})")

print()
print("--- values of another shape ---")
status, stored, _ = through_the_page(jellystat(record(1), record(2, "2026-01-06 19:00:00", NowPlayingItemName=["x"], DeviceName={"a": 1}), 5, None, "x"), "jellystat")
check(status == 303 and stored == [GOOD, "2026-01-06 19:00:00"], f"a list for a name, an object for a device, a number for a record ({status}, {stored})")
status, _, text = through_the_page(b"[" * 200_000 + b"]" * 200_000, "jellystat")
check(status == 303 and "not valid JSON" in text, f"JSON nested 200 000 deep is a message ({status}, {text[:0] or 'said' if 'not valid JSON' in text else text[:200]})")
last = scanner.last_scan("import") or {}
check(last.get("status") == "error", f"and the task log says so ({last.get('status')})")
for label, raw in (("a list of numbers", b"[1, 2]"), ("a number among the tables", b'[{"x": 1}, 5]'), ("a plain number", b"5"), ("no JSON", b"<html>")):
    status, _, text = through_the_page(raw, "jellystat")
    check(status == 303 and ("no playback table" in text or "not valid JSON" in text), f"{label}: a message ({status})")

print()
print("--- the shapes of a backup ---")
ONE = record(1, MediaStreams=[{"Codec": "hevc"}] * 3, TranscodingInfo={"x": 1})
for label, payload in (("a list of tables", [{"jf_libraries": [{"Id": "l"}]}, {"jf_playback_activity": [ONE]}]), ("an object of tables", {"jf_playback_activity": [ONE]}),
                       ("records alone", [ONE]), ("with a version beside", {"version": "1.1", "jf_playback_activity": [ONE]}), ("wrapped with one", {"version": "1.1", "backup": {"jf_playback_activity": [ONE]}}),
                       ("letters of every kind", [{"jf_playback_activity": [record(1, NowPlayingItemName="Žluťoučký \U0001F3DC   kůň")]}])):
    status, stored, _ = through_the_page(json.dumps(payload, ensure_ascii=False).encode(), "jellystat")
    check(status == 303 and stored == [GOOD], f"{label}: the play is read ({status}, {stored})")
check(rows("SELECT item_name FROM playback") == [("Žluťoučký \U0001F3DC   kůň",)], "with its name as it was")

print()
print("--- the memory of a big backup ---")
STREAM = {"Codec": "hevc", "Language": "cze", "ColorSpace": "bt709", "TimeBase": "1/1000", "VideoRange": "SDR", "DisplayTitle": "1080p HEVC SDR", "BitRate": 4500000,
          "Height": 1080, "Width": 1920, "Profile": "Main 10", "Type": "Video", "AspectRatio": "16:9", "IsExternal": False, "PixelFormat": "yuv420p10le", "Level": 120}
lines = [json.dumps(record(n, f"20{10 + n // 9000:02d}-{n // 700 % 12 + 1:02d}-{n // 24 % 28 + 1:02d}T{n % 24:02d}:00:00.000Z", NowPlayingItemName="Duna \U0001F3DC", MediaStreams=[STREAM] * 8),
                    ensure_ascii=False) for n in range(9000)]
raw = ('[{"jf_playback_activity":[' + ",".join(lines) + "]}]").encode()
del lines
tracemalloc.start()
result = asyncio.run(importers.import_jellystat_json(raw))
peak = tracemalloc.get_traced_memory()[1]
tracemalloc.stop()
check(result["status"] == "ok" and result["found"] == 9000 and peak < 3 * len(raw), f"a backup of {len(raw) >> 20} MB takes {peak >> 20} MB more ({peak / len(raw):.1f} times its size)")

print()
print("--- the plugin Playback Reporting asked through the connection ---")


def asked(status: int, headers: dict[str, str], body: bytes) -> tuple[str, str]:
    """What "Find out" and the import say to such an answer."""
    server.before = lambda request: httpx.Response(status, headers=headers, content=body)
    try:
        there, said = asyncio.run(importers.playback_reporting_available())
        done = asyncio.run(importers.import_playback_reporting(60))
    finally:
        server.before = None
    assert done["status"] == "error", done
    return f"{'found' if there else 'not found'}: {said}", str(done["message"])


for label, answer, expected in (
        ("a redirect to https", (301, {"location": "https://jellyfin.test/x"}, b"<html>"), "https://jellyfin.test"),
        ("a proxy's sign-in page", (200, {"content-type": "text/html"}, b"<html>Sign in</html>"), "Jellyfin"),
        ("a refused key", (401, {}, b""), "refused the API key")):
    found, imported = asked(*answer)
    check(found.startswith("not found") and expected in found and expected in imported and "VERSION MISMATCH" not in imported and "Expecting value" not in imported,
          f"{label} is the connection's fault ({found[:110]})")
found, imported = asked(404, {}, b"")
check("not installed" in found and "not installed" in imported, f"404: the plugin is not there ({found})")
found, imported = asked(500, {}, b"Error processing request. test-key-0123456789")
check("VERSION MISMATCH" in imported and "500: Error processing request." in imported and "test-key-0123456789" not in found + imported,
      f"an error of the plugin itself: what it says, without the key ({found})")
asked_twice: list[str] = []


def refuses_rowid(request: httpx.Request) -> httpx.Response:
    query = json.loads(request.content)["CustomQueryString"]
    asked_twice.append(query)
    if "rowid" in query:
        return httpx.Response(500, text="no such column: rowid")
    return httpx.Response(200, json={"colums": ["DateCreated", "UserId", "ItemId", "ItemType", "ItemName", "PlaybackMethod", "ClientName", "DeviceName", "PlayDuration"],
                                     "results": [["2026-03-01 10:00:00", "u1", "film9", "Movie", "Film 9", "DirectPlay", "Web", "PC", "3600"]]})


server.before = lambda request: refuses_rowid(request) if request.url.path.endswith("submit_custom_query") else None
result = asyncio.run(importers.import_playback_reporting(60))
server.before = None
check(result["status"] == "ok" and result["imported"] == 1 and len(asked_twice) == 2, f"a plugin that refuses rowid is asked without it ({result.get('imported')})")

print()
print(f"DONE - failures: {failures}")
sys.exit(1 if failures else 0)
