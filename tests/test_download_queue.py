# -*- coding: utf-8 -*-
r"""The live downloads as every app that downloads reads them (arr/download_queue.py), in Sonarr, Radarr, Lidarr and Readarr.

The reading is shared; here it runs for each of the four through its own client and over its own history. What a record,
a download and the card of one app say besides is guarded by tests/test_<app>_progress.py.

A) a record: its state in one word, the time left, sizes that make no sense;
B) downloads and blocks: the records of one download, a title in two downloads, the order;
C) what downloads and from where: the quality, the languages, the indexer - from the history where the queue names none;
D) liveness: the rhythm 5 s / 60 s, the command only while downloading and once per read of the queue, the memory shared by
   every viewer, an app that does not answer, a queue of an unexpected shape.

Run:
    .venv/bin/python tests/test_download_queue.py
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))
sys.path.insert(0, str(PROJECT / "tests"))

_tmp = tempfile.mkdtemp()
os.environ["JELLYSCOPE_HOME"] = _tmp
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "download-queue.db")
os.environ["SECRET_KEY"] = "download-queue-test-key-0123456789abcdef"
os.environ["JELLYFIN_URL"] = "http://127.0.0.1:1"
os.environ["JELLYFIN_API_KEY"] = "test-key"

import httpx  # noqa: E402

import _apps  # noqa: E402
from _package import substitute  # noqa: E402
from jellyscope import cards_base, db, services  # noqa: E402
from jellyscope.arr import lidarr, radarr, readarr, sonarr  # noqa: E402

failures = 0
db.init_db()
_apps.no_network()
KEY = "tajny-klic"


def check(condition: Any, label: str) -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label}")
    if not condition:
        failures += 1


# The app, its package, and where a record of its queue has the title.
APPS = (("sonarr", sonarr, "series", "seriesId"), ("radarr", radarr, "movie", "movieId"),
        ("lidarr", lidarr, "album", "albumId"), ("readarr", readarr, "book", "bookId"))

for app, module, own, own_id in APPS:
    print(f"=== {app} ===")
    queue = module.progress.QUEUE

    def record(number: int | None = 1, name: str = "Title", own: str = own, own_id: str = own_id, **values: Any) -> dict[str, Any]:
        """A queue record of the app: the running download of a title; no number = the app did not pair it with any."""
        return {own_id: number, own: {"id": number, "title": name} if number else None, "title": f"{name}.Release", "downloadId": f"D{number}",
                "status": "downloading", "trackedDownloadState": "downloading", "trackedDownloadStatus": "ok", "size": 1000, "sizeleft": 400,
                "timeleft": "00:10:00", "downloadClient": "Client", "protocol": "usenet", "indexer": "Nyaa",
                "quality": {"quality": {"name": "WEBDL-1080p"}, "revision": {"version": 1}}, **values}

    print("--- A) a record ---")
    states = {(status, tracked): queue.blocks([record(status=status, trackedDownloadState=tracked)])[0]["state"] for status, tracked in (
        ("downloading", "downloading"), ("queued", ""), ("paused", ""), ("delay", "downloading"), ("downloadClientUnavailable", "downloading"),
        ("completed", "importBlocked"), ("completed", "failedPending"), ("completed", "importing"), ("completed", "failed"), ("failed", ""),
        ("warning", "downloading"), ("odd", "x"), (None, None))}
    check(list(states.values()) == ["downloading", "waiting_client", "paused", "postponed", "client_not_responding", "stuck", "stuck", "importing", "failed",
                                    "failed", "warnings", "odd", "?"], f"the states; an unknown one as the app sent it ({list(states.values())})")
    # `importBlocked` exists only in newer versions of the apps. Older ones report a stuck import as "completed + importPending" with a
    # warning or an error - and so do the new ones when there is nothing to import in the folder.
    finished = [queue.blocks([record(status="completed", trackedDownloadState="importPending", trackedDownloadStatus=s, sizeleft=0)])[0]["state"]
                for s in ("ok", None, "warning", "Error")]
    check(finished == ["waiting_import", "waiting_import", "stuck", "stuck"]
          and queue.blocks([record(trackedDownloadStatus="warning")])[0]["state"] == "downloading",
          f"finished with a warning or an error at the import is stuck, without them it waits; what downloads keeps downloading ({finished})")
    sizes = [(b["size_bytes"], b["grabbed"], b["percent"]) for b in (queue.blocks([record(size=size, sizeleft=left)])[0] for size, left in (
        (1000, 400), ("7000", 0), (0, 0), (100, 500), (100, -5), (-5, 0), (None, None), ("x", "y"), (float("inf"), float("-inf"))))]
    check(sizes == [(1000, 600, 60), (7000, 7000, 100), (0, 0, None), (100, 0, 0), (100, 100, 100), *[(0, 0, None)] * 4],
          f"the progress of a size, and of sizes that make no sense ({sizes})")
    left = {t: queue.blocks([record(timeleft=t)])[0]["seconds_left"] for t in ("00:12:34", "1.02:03:04", "00:00:07.5000000", "00:12:34 x", "", None, 5)}
    check(list(left.values()) == [754, 93784, 7, None, None, None, None], f"the time left in every shape ({left})")

    print("--- B) downloads and blocks ---")
    one = queue.blocks([record(downloadId="A"), record(downloadId="A")])[0]
    check((one["count"], one["size_bytes"], one["grabbed"], len(one["downloads"])) == (1, 1000, 600, 1), "two records of one download: the size and the progress once")
    two = queue.blocks([record(downloadId="B", size=3000, sizeleft=3000, status="paused", timeleft="00:01:00", downloadClient="Other"),
                        record(downloadId="A", sizeleft=500), record(downloadId="C", size=0, sizeleft=0, timeleft="00:05:00")])[0]
    check((two["percent"], two["state"], two["seconds_left"], two["count"], two["size_bytes"], two["client"], two["protocol"]) == (12, "downloading", 600, 3, 4000, "", "usenet"),
          f"a title downloaded in several releases is one block: the sums, the state by the order, the longest time of what downloads, the client only where they agree ({two})")
    check([d["seconds_left"] for d in two["downloads"]] == [300, 600, None], "... its downloads in the order of the card, no time left for a paused one")
    check(queue.blocks([record(downloadId="A", status="odd"), record(downloadId="B", status="odd")])[0]["state"] == "odd", "... an unknown state they share stays")
    check([b["title_id"] for b in queue.blocks([record(1, "One", downloadId="M"), record(2, "Two", downloadId="M")])] == [1, 2], "one download for two titles: two blocks")
    unpaired = queue.blocks([record(None, "X", downloadId="N"), record(None, "Y", downloadId="N")])
    check([(b["title"], b["title_id"]) for b in unpaired] == [("X.Release", None), ("Y.Release", None)],
          f"two downloads the app did not pair are two blocks under the release's name, even with one download id ({unpaired})")
    nameless = queue.blocks([record(downloadId="", title="One.Release"), record(downloadId=None, title="Another.Release")])[0]
    check(nameless["count"] == 2, f"releases without a download id (held by a delay profile) are a download each ({nameless['count']})")
    waiting = [record(1, "E", status="completed", trackedDownloadState="importBlocked"), record(2, "D", status="completed", trackedDownloadState="importPending"),
               record(3, "C", status="paused"), record(4, "B", status="queued"), record(5, "Zebra", timeleft="00:20:00"), record(6, "alfa", timeleft="00:20:00"),
               record(7, "Beta", timeleft="00:05:00"), record(8, "Unknown time", timeleft=None)]
    order = [b["title"] for b in queue.blocks(waiting)]
    check(order == ["Beta", "alfa", "Zebra", "Unknown time", "B", "C", "D", "E"],
          f"the order: what downloads by the time left, then by the name whatever its case; then what waits, is paused and stuck ({order})")
    clients = [d["client"] for d in queue.blocks([record(downloadId=c, downloadClient=c) for c in ("b", "c", "a")])[0]["downloads"]]
    check(clients == ["a", "b", "c"], f"downloads alike in everything go by the client, not as the queue sends them ({clients})")

    print("--- C) what downloads and from where (19 Dec 2026) ---")
    full = queue.blocks([record(languages=[{"name": "Czech"}, {"id": 1}, "x", {"name": "English"}])])[0]
    check((full["quality"], full["indexer"], full["languages"]) == ("WEBDL-1080p", "Nyaa", ["Czech", "English"]), f"the quality, the indexer and the languages ({full})")
    bare = queue.blocks([record(indexer=None, quality=None, languages=None)])[0]
    check((bare["quality"], bare["languages"], bare["indexer"]) == ("", [], ""), "a record without any of it: empty")
    mixed = queue.blocks([record(downloadId="A", languages=[{"name": "Czech"}]),
                          record(downloadId="B", indexer="Other", quality={"quality": {"name": "DVD"}}, languages=[{"name": "Czech"}])])[0]
    check((mixed["quality"], mixed["indexer"], mixed["languages"]) == ("", "", ["Czech"]) and sorted(d["indexer"] for d in mixed["downloads"]) == ["Nyaa", "Other"],
          "two downloads of another quality and indexer: the block says neither, each download its own")
    columns = {c: None if c in {"item_id", "title_id", "resolution", "artist_id", "author_id", "size_bytes", "cf_score", "file_id"} else "" for c in module.sync.HISTORY.columns}
    module.sync.HISTORY.write([{**columns, "arr_id": number, "event_type": "grabbed", "happened_at": f"2026-12-{day:02d} 09:00:00", "indexer": indexer, "download_id": download}
                               for number, day, indexer, download in ((1, 19, "Newer", "TWICE"), (2, 1, "Older", "TWICE"), (3, 20, "", "TWICE"), (4, 19, "Known", "ONCE"))])
    filled = queue.fill_indexers([record(downloadId=download, indexer=indexer) for download, indexer in (("ONCE", None), ("TWICE", ""), ("ONCE", "Own"), ("", None), ("NEVER", None))])
    check([r["indexer"] for r in filled] == ["Known", "Newer", "Own", None, None],
          f"an indexer the queue does not name is the one of the newest grab with the download's id ({[r['indexer'] for r in filled]})")

    print("--- D) liveness ---")
    clock = {"now": 1000.0}
    real_now, queue.now = queue.now, lambda clock=clock: clock["now"]
    world: dict[str, Any] = {"queue": {"records": [record(), record(2, "Second", status="queued", indexer=None, downloadId="ONCE")], "totalRecords": 2}, "command": 201, "down": False}
    running = world["queue"]
    requests: list[tuple[str, str]] = []

    def live(request: httpx.Request, world: dict[str, Any] = world, requests: list[tuple[str, str]] = requests) -> httpx.Response:
        requests.append((request.method, request.url.host))
        if "hold" in world:
            world.pop("hold").wait(5)
        if world["down"]:
            raise httpx.ConnectError("Connection refused", request=request)
        if request.method == "POST" and isinstance(world["command"], Exception):
            raise world["command"]
        return httpx.Response(world["command"], json={"id": 1}) if request.method == "POST" else httpx.Response(200, json=world["queue"])

    def read(later: float = 0, module: Any = module, clock: dict[str, float] = clock) -> dict[str, Any]:
        """The state as the card asks for it, `later` seconds after the last time."""
        clock["now"] += later
        return asyncio.run(module.download_state())

    def asked(requests: list[tuple[str, str]] = requests) -> tuple[int, int]:
        """(how many times the queue was read, how many commands were sent) since the last time this was asked."""
        methods = [method for method, _host in requests]
        requests.clear()
        return methods.count("GET"), methods.count("POST")

    restore = substitute(module, f"{module.NAME}Client", getattr(_apps, f"{app}_client")(live))
    getattr(_apps, f"connect_{app}")()
    s = read()
    check((s["available"], s["error"], s["live"], s["refresh"], s["more_count"], s["incomplete"], len(s["blocks"])) == (True, "", True, 5, 0, False, 2) and asked() == (1, 0),
          f"the first read: something downloads, the rhythm of 5 s, no command is sent ({s})")
    check({b["title_id"]: b["indexer"] for b in s["blocks"]} == {1: "Nyaa", 2: "Known"} and set(queue.titles) == {1, 2},
          "... with the indexer from the history, and its titles are remembered")
    # Since 23. 11. 2026 the command goes beside the read (a hung app must not cost two time limits): both in this read.
    check(read(5)["available"] and asked() == (1, 1), "downloading: the next read sends the refresh command beside reading the queue")
    # The browser asks every 5 s measured on its side; the request arrives a few ms earlier or later. With a limit of exactly 5 s every
    # second command dropped out. So it goes with every real read - and thanks to the memory those are at least 4 s apart.
    check(read(4.99)["live"] and asked() == (1, 1), "a request a hair under 5 s: the queue is read and the command goes with it")
    check(read(1)["live"] and read()["live"] and asked() == (0, 0), "within 4 s it reads from the memory and sends no command")
    clock["now"] += 5
    threads = [threading.Thread(target=lambda module=module: cards_base.live(module.download_state)) for _ in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    check(asked() == (1, 1), "three viewers' cards at once: one request and one command")
    clock["now"] += 5

    async def three_slices(module: Any = module) -> None:
        await asyncio.gather(*(module.download_state() for _ in range(3)))

    asyncio.run(three_slices())
    check(asked() == (1, 1), "three slices at once in one loop: one request and one command too")
    # A page is drawn in a thread with a loop of its own, the card's slice in the server's: neither can wait for the other's read.
    clock["now"] += 61
    world["hold"] = hold = threading.Event()
    page = threading.Thread(target=read)
    page.start()
    for _ in range(500):
        if not requests:
            time.sleep(0.01)
    check(read()["available"] and asked() == (2, 0), "a page and a slice at once, each in its own loop: each reads for itself")
    hold.set()
    page.join(10)
    for _ in range(4):
        read(4.5), read(0.5)        # the second viewer: a real read; the first one: from the memory
    check(asked() == (4, 4), "two viewers 4.5 s apart: the command with every read, not with every other")
    world["queue"] = {"records": [], "totalRecords": 0}
    s = read(5)
    check((s["blocks"], s["live"], s["refresh"]) == ([], False, 60) and asked() == (1, 1), f"a cancelled download disappears at the next refresh, the rhythm of a minute ({s})")
    check(queue.titles == {}, f"... and its title is not remembered any more: its poster is not fetched, its number may be another title's after a reinstall ({set(queue.titles)})")
    check(read(60)["available"] and asked() == (1, 0), "after a calm (an empty queue) no command is sent")
    world.update(queue=running, command=500)
    read(60), asked()
    s = read(5)
    check(s["available"] and len(s["blocks"]) == 2 and asked() == (1, 1), "an error of the command does not stop reading the queue")
    world["command"] = TypeError("a mistake of ours")
    try:
        mistake = str(read(5)["error"])
    except TypeError as error:
        mistake = repr(error)
    check(mistake == "TypeError('a mistake of ours')" and asked() == (1, 1), f"... but a mistake of the program is not taken for the app's error, it goes on ({mistake})")
    world["command"] = 500
    check(read(61)["live"] and asked() == (1, 0), "... and nobody watching for a minute is a calm too")
    world.update(command=201, down=True)
    # Since 23. 11. 2026 the first error during a download is retried at the fast rhythm: a single answer slower than the short limit must
    # not stop the live card for a minute. A second error in a row is calm.
    s = read(5)
    check(not s["available"] and s["blocks"] == [] and s["refresh"] == 5 and asked()[0] == 1, f"the first error during a download: one more try at the fast rhythm ({s})")
    s = read(5)
    check(not s["available"] and s["refresh"] == 60 and "Connection refused" in s["error"] and KEY not in s["error"] and asked()[0] == 1,
          f"... the second one is calm, the error without the key ({s})")
    check([read(15)["refresh"] for _ in range(3)] == [60] * 3 and asked() == (0, 0), "... and the app is not tried again within a minute")
    check(not read(20)["available"] and asked() == (1, 0), "... then it is, without a command")
    world["down"] = False
    check(read(61)["available"] and asked() == (1, 0), "when it answers again, the card comes back")
    db.set_setting(f"arr_{app}_url", "http://elsewhere.test")
    read()
    check({host for _method, host in requests} == {"elsewhere.test"} and asked() == (1, 1), "a change of the address in Settings: it reads from the new one at once, not from the memory")
    db.set_setting(f"arr_{app}_url", "http://nas:port")
    s = read()
    check((s["available"], s["error"]) == (False, services.INVALID_ADDRESS) and asked() == (0, 0), f"an address that is none: an error, not a failing page ({s})")
    db.set_setting(f"arr_{app}_url", f"http://{app}.test")
    world["queue"] = {"records": [record(100 + n, f"Title {n:02d}") for n in range(70)], "totalRecords": 250}
    s = read(61)
    check((len(s["blocks"]), s["more_count"], s["incomplete"]) == (60, 10, True), "at most 60 blocks, the rest as a count; a queue over one page admits it")
    world["queue"] = {"records": 5, "totalRecords": "x"}
    check((read(5)["available"], read()["blocks"]) == (True, []), "a queue of an unexpected shape is an empty one")
    real_blocks, queue.blocks = queue.blocks, lambda records: records + 5
    s = read(61)
    queue.blocks = real_blocks
    check(not s["available"] and s["blocks"] == [] and s["error"], f"... and where it breaks the reading, the app's error, not a failing page ({s})")
    restore()
    queue.now, queue.memory = real_now, None

check(services.integer(float("inf")) == 0 and services.integer(float("nan"), None) is None, "infinity instead of a number (JSON allows it) is nonsense like any other")
print()
print(f"DONE - failures: {failures}")
sys.exit(1 if failures else 0)
