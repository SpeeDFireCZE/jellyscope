# -*- coding: utf-8 -*-
r"""What Sonarr, Radarr, Lidarr and Readarr have in common, over made-up apps that behave as the real ones do.

The audit of 22 Dec 2026 (area A7). How the real apps behave was read in the databases and the assemblies of Sonarr 4
and Radarr 6: ids given out one by one, pages by LIMIT and OFFSET, a history deleted together with its title, an import
written per episode with the size of the whole file, the old file of an upgrade deleted before the new one is copied, a
delayed release listed once per episode without a downloadId, releases of films as dates.

A) an app installed anew, or restored from its older backup, counts its records and titles from a smaller number again:
   the old history stays, the new downloads are added and told by the webhooks, every row leads to its own title;
B) the app's clock is hours off, or Jellyscope's own was for a while: no event is left out;
C) something disappears from the history while it is read page by page: nothing is skipped;
D) a deletion of the downloaded data cut short does not leave an empty history under a fresh mark; the dialog says what
   does not come back;
E) the calendar holds what comes out today, films, albums and books with the day and no invented hour, and the whole week;
F) a queue longer than its first page does not claim that nothing in it has an error; a delayed season pack is one
   download; the look-up of a missing indexer goes by the download, not through every grab;
G) the statistics: a file with two episodes is one file, an upgrade copied for twelve minutes is an upgrade, two films of
   one name are two; an indexer nothing of which has finished has no success rate in the API;
H) albums and books of one name lead to their own counterparts in the library;
I) an answer that comes byte by byte ends, a proxy's error page is one line of text, a sign-in server is not offered as
   the app's address;
J) a dashboard over several apps asks them all at once;
K) rules no test noticed being broken (faults planted one by one): the mark is when a sync began, the longest time left of
   a title, TVDB before TMDB, posters of what is not in the library yet stay, a whole folder imported is an import, and
   an upgrade pairs with an import of the same item.

Run:
    .venv/bin/python tests/test_download_apps.py
"""
from __future__ import annotations

import asyncio
import importlib
import os
import re
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))

_tmp = tempfile.mkdtemp()
os.environ["JELLYSCOPE_HOME"] = _tmp
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "download-apps.db")
os.environ["SECRET_KEY"] = "download-apps-test-key-0123456789abcdef"
os.environ["JELLYFIN_URL"] = "http://127.0.0.1:1"
os.environ["JELLYFIN_API_KEY"] = "test-key"

import httpx  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from jellyscope import accounts, cards, db, formatting, images, services, stats, web  # noqa: E402
from jellyscope.arr import registry  # noqa: E402
from jellyscope.books import book_title_key  # noqa: E402
from jellyscope.webhooks import sources  # noqa: E402

failures = 0
db.init_db()

APPS = ("sonarr", "radarr", "lidarr", "readarr")
ADMIN = {"role": "admin", "is_admin": True}
GB = 10 ** 9
# What differs between the four: the API's path, the title's id in a record, an import, a deletion, the list of titles.
SHAPE = {"sonarr": ("/api/v3/", "seriesId", "downloadFolderImported", "episodeFileDeleted", "series"),
         "radarr": ("/api/v3/", "movieId", "downloadFolderImported", "movieFileDeleted", "movie"),
         "lidarr": ("/api/v1/", "albumId", "trackFileImported", "trackFileDeleted", "album"),
         "readarr": ("/api/v1/", "bookId", "bookFileImported", "bookFileDeleted", "book")}


def check(condition: bool, label: str, detail: Any = "") -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label}{'' if condition or detail == '' else f' ({detail})'}")
    if not condition:
        failures += 1


def ago(**kwargs: float) -> datetime:
    return datetime.now(UTC).replace(microsecond=0) - timedelta(**kwargs)


def iso(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class App:
    """A made-up app: a history whose ids are given out one by one, answered in pages and since a time."""

    def __init__(self, app: str, titles: dict[int, str], base: int = 0, added: str = "2020-01-01T00:00:00Z") -> None:
        """`base`: what the ids of the title databases start from - another installation has other titles under its numbers."""
        self.app, self.titles, self.base, self.added = app, titles, base, added
        self.api, self.title_key, self.imported, self.deleted, self.list = SHAPE[app]
        self.history: list[dict[str, Any]] = []
        self.next_id = 1
        self.queue: list[dict[str, Any]] = []
        self.calendar: list[dict[str, Any]] = []
        self.asked: list[str] = []
        self.before_page: Callable[[int], None] | None = None

    def event(self, kind: str, title: int, moment: datetime, item: int = 0, episode: int = 1, quality: str = "WEBDL-1080p",
              download: str | None = None, **data: Any) -> None:
        name = self.titles[title]
        about: dict[str, dict[str, Any]] = {
            "sonarr": {"episodeId": item or title * 100, "series": {"title": name},
                       "episode": {"seasonNumber": 1, "episodeNumber": episode, "airDateUtc": "2026-01-01T00:00:00Z"}},
            "radarr": {"movie": {"title": name}},
            "lidarr": {"trackId": item, "artistId": 1, "album": {"title": name}, "artist": {"artistName": "Maker"}},
            "readarr": {"authorId": 1, "book": {"title": name}, "author": {"authorName": "Maker"}}}
        self.history.append({"id": self.next_id, "date": iso(moment), "eventType": {"imported": self.imported, "deleted": self.deleted}.get(kind, kind),
                             "sourceTitle": f"{name}.release", "quality": {"quality": {"name": quality, "resolution": 1080}}, "downloadId": download,
                             self.title_key: title, "data": {k: str(v) for k, v in data.items()}, **about[self.app]})
        self.next_id += 1

    def title(self, number: int, name: str) -> dict[str, Any]:
        own: dict[str, dict[str, Any]] = {
            "sonarr": {"tvdbId": self.base + number}, "radarr": {"tmdbId": self.base + number},
            "lidarr": {"foreignAlbumId": f"{self.base + number:08d}-0000-4000-8000-000000000000", "artistId": 1,
                       "artist": {"artistName": "Maker", "added": self.added}},
            "readarr": {"foreignBookId": str(self.base + number), "authorId": 1, "author": {"authorName": "Maker"}}}
        return {"id": number, "title": name, "added": self.added, **own[self.app]}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path, params = request.url.path.split(self.api, 1)[-1], request.url.params
        if path == "history":
            page, size = int(params["page"]), int(params["pageSize"])
            self.asked.append(f"page {page}")
            if self.before_page:
                self.before_page(page)
            ordered = sorted(self.history, key=lambda r: (r["date"], r["id"]), reverse=params["sortDirection"] == "descending")
            return httpx.Response(200, json={"totalRecords": len(ordered), "records": ordered[(page - 1) * size:page * size]})
        self.asked.append(path)
        if path == "history/since":
            return httpx.Response(200, json=[r for r in self.history if r["date"] >= params["date"]])
        if path == "system/status":
            return httpx.Response(200, json={"appName": registry.APPS[self.app].name, "version": "1"})
        if path == self.list:
            return httpx.Response(200, json=[self.title(number, name) for number, name in self.titles.items()])
        if path == "queue":
            return httpx.Response(200, json={"totalRecords": len(self.queue), "records": self.queue[:int(params["pageSize"])]})
        if path == "calendar":
            of = {"sonarr": "airDateUtc", "radarr": "digitalRelease"}.get(self.app, "releaseDate")
            return httpx.Response(200, json=[c for c in self.calendar if params["start"] <= c[of] <= params["end"]])
        return httpx.Response(200, json=[])


# Every client without a transport of its own (the web, the cards) talks to these.
NETWORK: dict[str, Callable[[httpx.Request], httpx.Response]] = {}


def no_answer(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("Connection refused", request=request)


services.demo_switch.transport = lambda name: httpx.MockTransport(NETWORK.get(name.lower(), no_answer))


def package(app: str) -> Any:
    return importlib.import_module(f"jellyscope.arr.{app}")


def connect(app: str, url: str = "") -> None:
    db.set_settings({f"arr_{app}_enabled": "1", f"arr_{app}_url": url or f"http://{app}.test", f"arr_{app}_api_key": "k" * 32})


def sync(app: str, fake: App) -> dict[str, int]:
    return asyncio.run(package(app).synchronize(httpx.MockTransport(fake)))


def forget_live(app: str) -> None:
    """The app's memory of its live state and queue emptied, as if a minute had passed."""
    package(app)
    sys.modules[f"jellyscope.arr.{app}.live"].CACHE.clear()
    progress = sys.modules[f"jellyscope.arr.{app}.progress"]
    progress.QUEUE.memory, progress.QUEUE.last = None, (float("-inf"), False)


def rows(app: str) -> list[dict[str, Any]]:
    return db.query_all(f"SELECT arr_id, event_type, happened_at, title, title_id FROM {app}_event ORDER BY happened_at, arr_id")


def left_out(app: str, fake: App) -> int:
    """How many events the app has and Jellyscope does not."""
    stored = {(r["arr_id"], r["happened_at"]) for r in rows(app)}
    return len([r for r in fake.history if (r["id"], r["date"].replace("T", " ").rstrip("Z")) not in stored])


told: list[tuple[str, dict[str, Any]]] = []
sources.delivery.emit = lambda event, data: told.append((event, data))
accounts.create("boss", "longpassword", is_admin=True)
boss = TestClient(web.app)
boss.post("/login", data={"username": "boss", "password": "longpassword"})

print("--- A) an app that counts from a smaller number again ---")
for app in APPS:
    connect(app)
    old = App(app, {1: "Old first", 2: "Old second"})
    for day in range(300, 100, -10):
        old.event("grabbed", 1 + day // 10 % 2, ago(days=day, hours=1), item=100 + day, download=f"OLD{day}", size=1)
        old.event("imported", 1 + day // 10 % 2, ago(days=day), item=100 + day, download=f"OLD{day}", size=1)
    sync(app, old)
    kind = {"lidarr": "album", "readarr": "book"}.get(app)
    if kind:
        images.save_title(kind, "1", b"\xff\xd8\xff" + b"x" * 50)          # the provisional cover of "Old first"
    new = App(app, {1: "New first", 2: "New second"}, base=500, added=iso(ago(hours=1)))
    for n in range(3):
        new.event("grabbed", 1 + n % 2, ago(minutes=50 - n), item=900 + n, download=f"NEW{n}", size=2)
        new.event("imported", 1 + n % 2, ago(minutes=40 - n), item=900 + n, download=f"NEW{n}", size=2)
        if kind:
            new.event("downloadImported", 1 + n % 2, ago(minutes=40 - n), download=f"NEW{n}")
    told.clear()
    result = sync(app, new)
    imports = [r["title"][:3] for r in rows(app) if r["event_type"] == SHAPE[app][2]]
    check((imports.count("Old"), imports.count("New")) == (20, 3), f"{app} installed anew: the old history stays and the new one is added",
          (imports.count("Old"), imports.count("New")))
    check(result["new_count"] == len(new.history), "... the sync counts the new records as new", result)
    check(len([1 for event, _ in told if event == "arr.download.imported"]) == 3, "... and the webhooks tell about them", told)
    names = {r["title_id"]: r["name"] for r in db.query_all(f"SELECT title_id, name FROM {app}_title")}
    astray = {(r["title"], names.get(r["title_id"])) for r in rows(app) if names.get(r["title_id"]) != r["title"]}
    check(not astray, "... every row leads to its own title, not to the one that has its number now", astray)
    if kind:
        check(images.load_title(kind, "1") is None, "... and the provisional cover of the old title is not shown for the new one")
    check(sync(app, new)["new_count"] == 0 and len(rows(app)) == 40 + len(new.history), "... the next sync changes nothing")
    asyncio.run(package(app).delete_downloaded_data())

    live = App(app, {1: "First", 2: "Second"})
    for hour in range(24 * 9, 0, -12):
        live.event("imported", 1, ago(hours=hour), item=1000 + hour, download=f"D{hour}", size=1)
        if hour == 24 * 7:
            backup = (list(live.history), live.next_id)
    sync(app, live)
    live.history, live.next_id = backup
    for n in range(4):
        live.event("imported", 2, ago(minutes=40 - n), item=2000 + n, download=f"R{n}", size=1)
    sync(app, live)
    check(len(rows(app)) == 22, f"{app} restored from its backup of last week: the week stays and the new imports are added", len(rows(app)))
    asyncio.run(package(app).delete_downloaded_data())

print("--- B) clocks ---")
START = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
real_utcnow = db.utcnow


def missing_after_two_days(app: str, app_off: timedelta, own_off: timedelta, every: int) -> int:
    """An event every ten minutes for two days, a sync every `every` hours. `own_off`: Jellyscope's clock, for the first ten hours."""
    asyncio.run(package(app).delete_downloaded_data())
    fake, now = App(app, {1: "First"}), START
    db.utcnow = lambda: (now + (own_off if now < START + timedelta(hours=10) else timedelta(0))).strftime(db.TIME_FORMAT)
    try:
        fake.event("imported", 1, now + app_off - timedelta(days=30), item=1)
        sync(app, fake)
        for n in range(1, 2 * 24 * 6 + 1):
            now = START + timedelta(minutes=10 * n)
            fake.event("imported", 1, now + app_off, item=n + 1)
            if n % (6 * every) == 0:
                sync(app, fake)
    finally:
        db.utcnow = real_utcnow
    return left_out(app, fake)


for app in APPS:
    zero = timedelta(0)
    found = [missing_after_two_days(app, zero, zero, 6), missing_after_two_days(app, timedelta(hours=-2), zero, 1),
             missing_after_two_days(app, timedelta(hours=3), zero, 1), missing_after_two_days(app, zero, timedelta(days=1), 6)]
    check(found == [0, 0, 0, 0], f"{app}: no event is left out with the same clock, the app's two hours behind, three ahead, and Jellyscope's "
          "own a day ahead for ten hours", found)
    asyncio.run(package(app).delete_downloaded_data())

print("--- C) a history that changes while it is read ---")
for app in APPS:
    fake = App(app, {1: "Deleted meanwhile", 2: "Kept"})
    for n in range(3500):
        fake.event("imported", 1 if n < 300 else 2, ago(minutes=10 * (3500 - n)), item=n + 1)

    def drop(page: int, fake: App = fake) -> None:
        if page == 3 and len(fake.history) == 3500:
            del fake.history[:300]

    fake.before_page = drop
    sync(app, fake)
    check(left_out(app, fake) == 0, f"{app}: a title is deleted while the third page is read - nothing of the others is skipped", left_out(app, fake))

    def shrink(page: int, fake: App = fake) -> None:
        if page > 1:
            del fake.history[:1]

    fake.before_page = shrink
    db.set_setting(f"arr_{app}_last_sync", "")
    fake.asked.clear()
    try:
        sync(app, fake)
        error = ""
    except services.ServiceError as failed:
        error = str(failed)
    check("kept changing" in error and db.get_setting(f"arr_{app}_last_sync") == "",
          "... one that never stops changing is an error and the mark does not move", error or fake.asked)
    asyncio.run(package(app).delete_downloaded_data())

print("--- D) the downloaded data deleted ---")
real_set_settings = db.set_settings
for app in APPS:
    fake = App(app, {1: "First"})
    for day in range(30, 0, -1):
        fake.event("imported", 1, ago(days=day), item=day)
    sync(app, fake)

    def cut_short(_values: dict[str, str]) -> None:
        raise OSError("the disk is full")

    db.set_settings = cut_short
    try:
        asyncio.run(package(app).delete_downloaded_data())
    except OSError:
        pass
    finally:
        db.set_settings = real_set_settings
    sync(app, fake)
    check(len(rows(app)) == 30, f"{app}: a deletion cut short, then a sync - the history is whole", len(rows(app)))
    page = boss.get("/settings?section=arr").text
    dialog = page.partition(f'id="modal-arr-delete-{app}"')[2].partition("</dialog>")[0]
    check("will not come back after deleting" in dialog, "... and the dialog says which records do not come back")
    asyncio.run(package(app).delete_downloaded_data())

print("--- E) the calendar ---")
zone = formatting.zone()
today = datetime.now(UTC).astimezone(zone).date()
for app in APPS:
    of = {"sonarr": "airDateUtc", "radarr": "digitalRelease"}.get(app, "releaseDate")
    fake = App(app, {1: "First"})
    if app == "sonarr":
        midnight = datetime.now(UTC).astimezone(zone).replace(hour=0, minute=0, second=0, microsecond=0)
        moments = [midnight, *(datetime.now(UTC) + timedelta(hours=3 * n) for n in range(1, 41))]
        fake.calendar = [{"id": n, of: iso(m), "series": {"title": f"Title {n}"}, "seasonNumber": 1, "episodeNumber": n} for n, m in enumerate(moments)]
    else:
        fake.calendar = [{"id": n, "title": f"Title {n}", of: f"{today + timedelta(days=n // 6)}T00:00:00Z"} for n in range(42)]
    NETWORK[app] = fake
    forget_live(app)
    state = asyncio.run(package(app).live_state())
    check([c["title"] for c in state["calendar"]][:1] == ["Title 0"] and len(state["calendar"]) == len(fake.calendar),
          f"{app}: what comes out today is in it, and all of the week", (len(state["calendar"]), len(fake.calendar)))
    card = next(c for c in registry.APPS[app].cards() if c.key.endswith("_calendar"))
    html = boss.get(f"/arr/{app}").text
    html = html.partition(card.name)[2].partition("<tr")[2].partition("</tr>")[0]
    first = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html)).strip()
    if app != "sonarr":
        check(f"{today.day}.{today.month}.{today.year}" in first and not re.search(r"\d:\d\d", first),
              "... with the day the app gave, whatever the zone, and no hour it did not give", first)

print("--- F) the queue ---")
for app in APPS:
    fake = App(app, {n: f"Title {n}" for n in range(1, 151)})
    record = {"size": 10, "sizeleft": 10, "status": "queued", "trackedDownloadStatus": "ok"}
    fake.queue = [{**record, "id": n, SHAPE[app][1]: n, "downloadId": f"D{n}", "title": f"R{n}"} for n in range(1, 150)]
    fake.queue.append({**record, "id": 150, SHAPE[app][1]: 150, "downloadId": "D150", "title": "R150", "status": "completed", "trackedDownloadStatus": "warning"})
    NETWORK[app] = fake
    forget_live(app)
    html = boss.get(f"/arr/{app}").text
    check("Nothing in the queue has an error." not in html and "The queue is longer than fits here." in html,
          f"{app}: a queue of 150, the last one stuck - the card does not claim there is nothing, it says the queue is longer")
    fake.queue = fake.queue[:20]
    forget_live(app)
    check("Nothing in the queue has an error." in boss.get(f"/arr/{app}").text, "... a queue read to its end: nothing in it has an error")
    with db.connect() as conn:
        conn.execute(f"INSERT INTO {app}_event (arr_id, event_type, happened_at, indexer, download_id) VALUES (1, 'grabbed', ?, 'Known', 'D1')", (db.utcnow(),))
    forget_live(app)
    asked: list[tuple[str, Any]] = []
    real_query_all = db.query_all
    db.query_all = lambda sql, params=(): (asked.append((sql, params)), real_query_all(sql, params))[1]
    try:
        block = next(b for b in asyncio.run(package(app).download_state())["blocks"] if b["title_id"] == 1)
    finally:
        db.query_all = real_query_all
    check(block["indexer"] == "Known", "... an indexer the queue does not name comes from the history", block["indexer"])
    if db.current_dialect() == "sqlite":
        sql, params = next(q for q in asked if f"{app}_event" in q[0] and "indexer" in q[0])
        plan = " ".join(r["detail"] for r in db.query_all("EXPLAIN QUERY PLAN " + sql, params))
        check(f"idx_{app}_event_download" in plan, "... and is looked up by the download, not through every grab of the history", plan)
    asyncio.run(package(app).delete_downloaded_data())
sonarr = package("sonarr")
progress = sys.modules["jellyscope.arr.sonarr.progress"]
pack = [{"seriesId": 1, "series": {"title": "Show"}, "episode": {"seasonNumber": 1, "episodeNumber": n, "title": ""}, "title": "Show.S01.1080p-GRP",
         "size": 40 * GB, "sizeleft": 40 * GB, "status": "delay"} for n in range(1, 11)]
block = progress.QUEUE.blocks(pack)[0]
check((block["count"], block["size_bytes"], block["description"]) == (1, 40 * GB, "S01E01-E10"),
      "a season pack held by a delay profile (ten records without a downloadId) is one download of its size", (block["count"], block["size_bytes"]))
two = progress.QUEUE.blocks([{**pack[0], "title": "Show.S01E01-A"}, {**pack[1], "title": "Show.S01E02-A"}])[0]
check(two["count"] == 2, "... two delayed releases are two", two["count"])

print("--- G) the statistics ---")
fake = App("sonarr", {1: "Cartoon"})
sync("sonarr", fake)
db.set_setting("arr_sonarr_last_sync", ago(days=2).strftime(db.TIME_FORMAT))
for e in range(1, 13):
    fake.event("grabbed", 1, ago(days=1, hours=2), item=e, episode=e, download="PACK", indexer="Ix", size=6 * GB)
for e in range(1, 13):
    fake.event("imported", 1, ago(days=1, seconds=-20 * ((e + 1) // 2)), item=e, episode=e, download="PACK", size=GB, fileId=(e + 1) // 2)
told.clear()
sync("sonarr", fake)
additions = stats.sonarr_additions(7)
largest = stats.sonarr_largest(7, limit=50)
check((sum(r["count"] for r in additions), sum(r["size_bytes"] for r in additions)) == (6, 6 * GB), "twelve episodes in six files: six files, six gigabytes",
      (sum(r["count"] for r in additions), sum(r["size_bytes"] for r in additions)))
check(sorted(r["episode"] for r in largest) == [f"S01E{n:02d}-E{n + 1:02d}" for n in range(1, 12, 2)], "... each once among the largest", largest)
check(stats.sonarr_sources(7)["indexers"] == [{"name": "Ix", "count": 6, "size_bytes": 6 * GB}], "... and for its indexer", stats.sonarr_sources(7)["indexers"])
check([d["size_bytes"] for event, d in told if event == "arr.download.imported"] == [6 * GB], "... and in the webhook", told)
for e in (1, 2):
    fake.event("deleted", 1, ago(hours=3), item=e, episode=e, quality="WEBDL-1080p", reason="Upgrade", size=GB)
for e in (1, 2):
    fake.event("imported", 1, ago(hours=3), item=e, episode=e, quality="Bluray-1080p", size=3 * GB, fileId=77)
sync("sonarr", fake)
check((sum(r["upgrade_count"] for r in stats.sonarr_additions(7)), stats.sonarr_upgrades(7)["count"]) == (1, 1),
      "... its better version is one upgrade, on both cards", (stats.sonarr_additions(7), stats.sonarr_upgrades(7)))
with db.connect() as conn:         # as a database from before the column has it
    if "file_id" in conn.table_columns("sonarr_event"):
        conn.execute("UPDATE sonarr_event SET file_id = NULL")
db.set_setting("arr_sonarr_history_version", "")
fake.asked.clear()
sync("sonarr", fake)
check("page 1" in fake.asked and sum(r["count"] for r in stats.sonarr_additions(7)) == 7, "a history stored before the column is read once more", fake.asked)
fake.asked.clear()
sync("sonarr", fake)
check("page 1" not in fake.asked, "... only once", fake.asked)
asyncio.run(sonarr.delete_downloaded_data())
for app in ("sonarr", "radarr"):
    fake, moment = App(app, {1: "Dune", 2: "Dune"}), ago(days=1)
    fake.event("imported", 1, moment - timedelta(hours=2), quality="WEBDL-1080p", download="A", size=GB)
    fake.event("grabbed", 1, moment - timedelta(hours=1), quality="Remux-2160p", download="B", size=80 * GB, releaseSource="Rss")
    fake.event("deleted", 1, moment, quality="WEBDL-1080p", reason="Upgrade")
    fake.event("imported", 1, moment + timedelta(minutes=12), quality="Remux-2160p", download="B", size=80 * GB)
    fake.event("deleted", 2, moment, quality="DVD", reason="Upgrade")
    fake.event("imported", 2, moment, quality="WEBDL-1080p", download="C", size=GB)
    sync(app, fake)
    upgrades = getattr(stats, f"{app}_upgrades")(7)
    check([tuple(t.values()) for t in upgrades["transitions"]] == [("DVD", "WEBDL-1080p", 1), ("WEBDL-1080p", "Remux-2160p", 1)] and upgrades["how"].get("automatic") == 1,
          f"{app}: an upgrade whose file was copied for twelve minutes is one, from a quality to a quality", (upgrades["transitions"], upgrades["how"]))
    check([(t["title"], t["title_id"], t["count"]) for t in upgrades["titles"]] == [("Dune", 1, 1), ("Dune", 2, 1)], "... two titles of one name are two rows", upgrades["titles"])
    fake.event("grabbed", 1, ago(hours=1), download="Z", indexer="Fresh")
    sync(app, fake)
    share = {i["name"]: i["success_share"] for i in package(app).api_stats(30, {})["indexers"]}
    check(share["Fresh"] is None, "... and an indexer whose only download still runs has no success share in the API (0 = all failed)", share)
    asyncio.run(package(app).delete_downloaded_data())

print("--- H) albums and books of one name ---")
RELEASE = [f"{n:08d}-0000-4000-8000-000000000000" for n in range(5)]


def paired(app: str, table: str, titles: list[dict[str, Any]], library: list[dict[str, Any]], pair: str) -> list[str]:
    """What the titles of the app (numbers from 1) are paired with."""
    with db.connect() as conn:
        for name, records in ((f"{app}_title", [{"title_id": n, **t} for n, t in enumerate(titles, 1)]), (table, library)):
            conn.execute(f"DELETE FROM {name}")
            for r in records:
                conn.execute(f"INSERT INTO {name} ({', '.join(r)}) VALUES ({', '.join('?' * len(r))})", tuple(r.values()))
    getattr(sys.modules[f"jellyscope.arr.{app}.titles"], pair)()
    return [r["jellyfin_id"] for r in db.query_all(f"SELECT jellyfin_id FROM {app}_title ORDER BY title_id")]


weezer = [{"name": "Weezer", "artist": "Weezer", "mb_release_group": RELEASE[n], "mb_releases": RELEASE[n], "released_at": f"{year}-05-10 00:00:00"}
          for n, year in enumerate((1994, 2001, 2019))]
blue = {"id": "blue", "name": "Weezer", "artist": "Weezer", "year": 1994, "musicbrainz_id": RELEASE[0]}
green = {"id": "green", "name": "Weezer", "artist": "Weezer", "year": 2001, "musicbrainz_id": ""}
found = paired("lidarr", "music_album", weezer, [blue], "_pair_albums")
check(found == ["blue", "", ""], "three albums of one name, one of them in the library by its id: the others lead nowhere", found)
found = paired("lidarr", "music_album", weezer, [{**blue, "musicbrainz_id": ""}, green], "_pair_albums")
check(found == ["blue", "green", ""], "... without ids the year decides", found)
found = paired("lidarr", "music_album", weezer[:1], [{**blue, "musicbrainz_id": "", "year": 2016}], "_pair_albums")
check(found == ["blue"], "... an album without a namesake pairs by its name, whatever the year of the files", found)
found = paired("lidarr", "music_album", [weezer[0], weezer[0]], [{**blue, "musicbrainz_id": "", "year": 2016}], "_pair_albums")
check(found == ["blue", "blue"], "... and so does one removed from the app and added again (two rows, one album)", found)
mort = [{"name": "Mort", "author": "Terry Pratchett", "foreign_book_id": str(n), "isbns": isbn, "released_at": f"{year}-01-01 00:00:00"}
        for n, (isbn, year) in enumerate((("9780552131063", 1987), ("9781473200104", 2015)))]
book = {"id": "mort", "name": "Mort", "title": "Mort", "author": "Terry Pratchett", "title_key": book_title_key("Mort", "Terry Pratchett"), "isbn": "9780552131063"}
found = paired("readarr", "book", mort, [book], "_pair_books")
check(found == ["mort", ""], "two books of one title, one in the library by its ISBN: the other leads nowhere", found)
found = paired("readarr", "book", mort[1:], [{**book, "isbn": ""}], "_pair_books")
check(found == ["mort"], "... a book without a namesake pairs by its title and author", found)
with db.connect() as conn:
    for table in ("lidarr_title", "readarr_title", "music_album", "book"):
        conn.execute(f"DELETE FROM {table}")


class Slow(BaseHTTPRequestHandler):
    """A server that accepts the connection and says nothing, or a byte at a time (`/drip`)."""
    protocol_version = "HTTP/1.1"

    def log_message(self, *_args: Any) -> None:
        pass

    def do_GET(self) -> None:
        try:
            if "/drip/" not in self.path:
                time.sleep(20)
                return
            self.send_response(200)
            self.send_header("Content-Length", "100")
            self.end_headers()
            for _ in range(100):
                self.wfile.write(b" ")
                self.wfile.flush()
                time.sleep(0.2)
        except OSError:
            pass

    do_POST = do_GET


print("--- I) answers that do not end, pages of a proxy ---")
server = ThreadingHTTPServer(("127.0.0.1", 0), Slow)
server.daemon_threads = True
threading.Thread(target=server.serve_forever, daemon=True).start()
here = f"http://127.0.0.1:{server.server_address[1]}"
real_transport = services.demo_switch.transport
services.demo_switch.transport = lambda name: None        # the network


async def of_drip() -> str:
    client = services.HttpClient("App", here + "/drip", "/api/v3/", "k" * 32, timeout=httpx.Timeout(0.5))
    async with client:
        try:
            await client._get("queue")
        except services.ServiceError as failed:
            return str(failed)
    return "it ended well"


started = time.monotonic()
said = asyncio.run(of_drip())
check("did not answer in time" in said and time.monotonic() - started < 3, "an app that sends a byte every fifth of a second ends in time",
      (said, round(time.monotonic() - started, 1)))


def says(answer: httpx.Response) -> str:
    return asyncio.run(package("sonarr").check_connection("https://sonarr.example.com", "k" * 32, httpx.MockTransport(lambda _request: answer)))[1]


text = says(httpx.Response(502, text="<html>\r\n<head><title>502 Bad Gateway</title></head>\r\n<body>\r\n<hr>nginx</body></html>\n2026-12-23 INFO forged"))
check("502 Bad Gateway nginx" in text and "<" not in text and "\n" not in text, "a proxy's error page is one line of text, without its source", repr(text))
text = says(httpx.Response(500, text="x" * 3990 + "k" * 32))
check("kkkk" not in text, "... and a key the answer repeats is still not in it")
text = says(httpx.Response(302, headers={"location": "https://auth.example.com/?rd=x"}))
check("Enter the address" not in text and "proxy login" in text, "a redirect to a sign-in server is not offered as the app's address", text)
text = says(httpx.Response(301, headers={"location": "https://sonarr.example.com/base/api/v3/system/status"}))
check(text.endswith("Enter the address https://sonarr.example.com/base directly."), "... one on the same server is", text)

print("--- J) several apps at once ---")
for app in APPS:
    connect(app, here)
    forget_live(app)
wanted = [c for c in cards.ALL_CARDS if c.key in {f"arr_{app}_live_numbers" for app in APPS} | {f"arr_{app}_downloading" for app in APPS}]
started = time.monotonic()
data = cards.data_for(wanted, 30, None, ADMIN)
took = time.monotonic() - started
check(len(wanted) == 8 and not any(data[f"arr_{app}_live_numbers"]["available"] for app in APPS), "a dashboard over four apps that do not answer says so")
check(took < 2 * services.LIVE_TIMEOUT.read, f"... and waits for them at once, not for one after another ({took:.1f} s)")
services.demo_switch.transport = real_transport
server.shutdown()

print("--- K) rules no test noticed being broken ---")
fake, clock = App("sonarr", {1: "Show", 2: "Other"}), START
for n in range(1500):
    fake.event("grabbed", 1, START - timedelta(minutes=1500 - n), item=n + 1)


def pass_two_hours(_page: int) -> None:
    global clock
    clock += timedelta(hours=2)


fake.before_page = pass_two_hours
db.utcnow = lambda: clock.strftime(db.TIME_FORMAT)
try:
    sync("sonarr", fake)
finally:
    db.utcnow = real_utcnow
check(db.get_setting("arr_sonarr_last_sync") == START.strftime(db.TIME_FORMAT), "the mark is when the sync began: what the app wrote meanwhile is asked for next time",
      db.get_setting("arr_sonarr_last_sync"))
fake.before_page = None
fake.event("deleted", 1, ago(hours=5), item=11, quality="DVD", reason="Upgrade")
fake.event("seriesFolderImported", 2, ago(hours=5, minutes=-1), item=21, quality="SDTV")
fake.event("imported", 1, ago(hours=5, minutes=-5), item=11, quality="Bluray-1080p")
sync("sonarr", fake)
check([tuple(t.values()) for t in stats.sonarr_upgrades(7)["transitions"]] == [("DVD", "Bluray-1080p", 1)], "an upgrade pairs with an import of the same episode, not with a nearer one of another",
      stats.sonarr_upgrades(7)["transitions"])
check([(r["count"], r["upgrade_count"]) for r in stats.sonarr_additions(7) if r["count"]] == [(2, 1)], "a file of a whole folder imported by hand is an import too", stats.sonarr_additions(7))
asyncio.run(sonarr.delete_downloaded_data())

record = {"seriesId": 1, "series": {"title": "Show"}, "size": 10, "sizeleft": 5, "status": "downloading", "trackedDownloadState": "downloading"}
block = progress.QUEUE.blocks([{**record, "downloadId": "A", "timeleft": "00:10:00"}, {**record, "downloadId": "B", "timeleft": "02:00:00"}])[0]
check(block["seconds_left"] == 7200, "a title with two downloads is done when the longer one is", block["seconds_left"])

with db.connect() as conn:
    conn.executemany("INSERT INTO sonarr_title (title_id, name, tvdb_id, tmdb_id) VALUES (?, ?, ?, ?)", [(1, "Show", "71", "81"), (2, "Other", "", "82")])
sys.modules["jellyscope.arr.sonarr.titles"]._pair_series([
    {"id": "seriesbytvdb", "tvdb_id": "71", "tmdb_id": "", "imdb_id": ""}, {"id": "seriesbytmdb", "tvdb_id": "", "tmdb_id": "81", "imdb_id": ""}])
check(db.query_value("SELECT jellyfin_id FROM sonarr_title WHERE title_id = 1") == "seriesbytvdb", "a series is paired by its TVDB id first: Sonarr knows it by that one")
for tmdb in ("81", "82"):
    images.save_title("tv", tmdb, b"\xff\xd8\xff" + b"x" * 50)
with db.connect() as conn:
    conn.execute("INSERT INTO items (id, name, type, series_id, is_missing) VALUES ('episode', 'Pilot', 'Episode', 'seriesbytvdb', 0)")
gone = sys.modules["jellyscope.arr.sonarr.posters"].clean_up_posters()
check(gone == 1 and images.load_title("tv", "82") is not None, "the provisional poster of a series that is not in the library yet stays", gone)
with db.connect() as conn:
    conn.execute("DELETE FROM items")
    conn.execute("DELETE FROM sonarr_title")

print()
print(f"DONE - failures: {failures}")
sys.exit(1 if failures else 0)
