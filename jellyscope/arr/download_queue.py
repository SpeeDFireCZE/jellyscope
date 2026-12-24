"""The live downloads: what an app downloads right now and how far it is - what every app that has a queue does the same way.

The card "Downloading" shows an app's queue by titles and refreshes itself. The queue is read and put together here:

* **A queue record is not a download.** Records with the same `downloadId` of one title are merged into downloads, and those
  are grouped by title into **blocks** (`blocks`): a title downloaded twice (two releases) is one block with two downloads.
* **Liveness.** An app refreshes the progress from the download client only once a minute. While something downloads and
  somebody watches, Jellyscope sends it a refresh command before every real read of the queue (`refresh_downloads` of the
  client). Thanks to the memory the reads are at least TTL seconds apart, however many people watch - so the command never
  goes more often; with one viewer it goes with every refresh of the card (every FAST_REFRESH seconds). Without downloads
  nothing is sent and the card asks only once a minute (`refresh`).
* **A memory** of a few seconds: several open cards and windows share one request. It carries the app's address and the
  key's fingerprint, so a change in Settings shows at once.

The app's messages (paths on the disk, the clients' addresses) are never read from the queue (see QUEUE_FIELDS of the
client) - the card shows them to nobody.

Called from two worlds: from the card's slice (the server's loop) and from drawing the page (a thread with its own loop,
cards_base.live). Concurrent reads in one loop share one task; threads queue up in live() and the next one reads from the
memory. The command is guarded by a short lock with no waiting inside.

An app is a subclass of `DownloadQueue` in its own `progress.py`: it says what title a record belongs to and what its
downloads and blocks say besides. This file names no app and no app's table - it gets both as values (guarded by
tests/test_arr_tree.py).
"""
from __future__ import annotations

import asyncio
import logging
import re
import threading
import time
from collections import Counter
from collections.abc import Iterable
from typing import Any

from .. import db
from ..services import LIVE_TIMEOUT, HttpClient, ServiceError, as_dict, integer, settings_fingerprint

log = logging.getLogger("jellyscope.arr")

Row = dict[str, Any]

FAST_REFRESH = 5             # seconds between refreshes of the card while something downloads
CALM_REFRESH = 60            # seconds between refreshes when nothing downloads or the app does not answer
TTL = 4.0                    # seconds in the memory (and the shortest time between commands); an error is kept CALM_REFRESH seconds
MAX_BLOCKS = 60              # how many blocks the card gets at most; of the rest it gives the count

# The order of blocks in the card: what downloads, then waiting and paused, then finished and stuck.
BLOCK_ORDER = ("downloading", "waiting_client", "paused", "postponed", "client_not_responding",
               "importing", "waiting_import", "stuck", "failed", "warnings")
# The state of a block with several downloads: the first of these that at least one of them has.
STATE_PRIORITY = ("downloading", "stuck", "failed", "warnings", "client_not_responding",
                  "importing", "waiting_import", "waiting_client", "paused", "postponed")
_BY_STATUS = {"downloading": "downloading", "queued": "waiting_client", "paused": "paused", "delay": "postponed",
              "downloadclientunavailable": "client_not_responding", "warning": "warnings"}
_TIME = re.compile(r"(?:(\d+)\.)?(\d{1,2}):(\d{2}):(\d{2})(?:\.\d+)?")

# What a queue remembers of its last read: (when loaded, the address and the key's fingerprint, state, error).
Remembered = tuple[float, str, Row, ServiceError | None]


# ---------------------------------------------------------------------------
# One record of the queue
# ---------------------------------------------------------------------------

def seconds(text: Any) -> int | None:
    """The time left from the queue (`00:12:34`, with days `1.02:03:04`) in seconds. What is no time is None."""
    match = _TIME.fullmatch(text) if isinstance(text, str) else None
    if not match:
        return None
    days, hours, minutes, secs = (int(part or 0) for part in match.groups())
    return ((days * 24 + hours) * 60 + minutes) * 60 + secs


def _state(record: Row) -> str:
    """The state of a queue record in one word (the keys see BLOCK_ORDER). An unknown one as the app sent it."""
    status = str(record.get("status") or "")
    tracked = str(record.get("trackedDownloadState") or "").lower()
    if tracked in ("importblocked", "failedpending"):
        return "stuck"
    if tracked == "importing":
        return "importing"
    if "failed" in (status.lower(), tracked):
        return "failed"
    if status.lower() == "completed":
        # A finished download the app reports a warning or an error for will not be imported by itself
        # (nothing to import in the folder, it cannot be paired). `importBlocked` exists only in newer
        # versions of the apps; older ones report it only this way. The card of the queue with an error
        # or a warning ("Queue items with an error or warning") shows the same record.
        return "stuck" if str(record.get("trackedDownloadStatus") or "").lower() in ("warning", "error") else "waiting_import"
    return _BY_STATUS.get(status.lower()) or status or "?"


def _release(record: Row) -> Row:
    """What is downloaded and from where: the quality's name, the languages' names (as the app names them; an app whose
    queue has none gives an empty list) and the indexer - for the line under the progress (cards_base.release_details)."""
    quality = as_dict(as_dict(record.get("quality")).get("quality"))        # {"quality": {"name": "WEBDL-1080p", ...}, "revision": {...}}
    languages = record.get("languages")
    names = [as_dict(language).get("name") for language in languages] if isinstance(languages, list) else []
    return {"quality": str(quality.get("name") or ""), "indexer": str(record.get("indexer") or ""), "languages": [str(n) for n in names if n]}


def _lacks_indexer(record: Row) -> bool:
    """A queue record without an indexer that the history can name one for: it has a download id."""
    return not record.get("indexer") and bool(record.get("downloadId"))


# ---------------------------------------------------------------------------
# Downloads and blocks
# ---------------------------------------------------------------------------

def _percent(grabbed: int, size: int) -> int | None:
    return int(grabbed * 100 / size) if size else None


def _agreed(values: Iterable[Any], otherwise: Any = "") -> Any:
    """The one value all of them have, else `otherwise`."""
    seen = set(values)
    return seen.pop() if len(seen) == 1 else otherwise


def _sort_key(block: Row) -> tuple[int, float, str, str, str]:
    """The order of blocks in the card and of downloads in the dialog: state, time left, name, what it carries and finally
    the client. The last two decide between downloads of one title with the same state and time - otherwise they would go
    as the queue happens to send them (the second part above the first)."""
    order = BLOCK_ORDER.index(block["state"]) if block["state"] in BLOCK_ORDER else len(BLOCK_ORDER)
    return (order, block["seconds_left"] if block["seconds_left"] is not None else float("inf"), block["title"].lower(),
            block.get("description") or "", block["client"])


class DownloadQueue:
    """The queue of one app; one object per app, made in its `progress.py`."""

    # What the app says about itself.
    name: str                               # how it calls itself
    prefix: str                             # its settings start with it: <prefix>_url, <prefix>_api_key
    table: str                              # its history: the grab names the indexer a queue record lacks
    client: type[HttpClient]

    now = staticmethod(time.monotonic)      # the clock (tests substitute it)

    def __init__(self) -> None:
        self.memory: Remembered | None = None                       # the last read
        self.titles: dict[Any, Row] = {}                            # {title id: its block} of the queue read last
        self.last: tuple[float, bool] = (float("-inf"), False)      # (when it was read last, whether something downloaded)
        self.last_command = float("-inf")                           # when the last refresh command went
        self._loading: dict[str, asyncio.Task[Remembered]] = {}     # {the settings' fingerprint: the read running now, or the last}
        self._lock = threading.Lock()
        self.failure = self.client.error_class                      # the app's error

    # --- what the app adds ---

    def title(self, record: Row) -> Row:
        """What a block says about its title: at least `title_id` (its id in the app) and `title`. A record the app did not
        pair with a title has the id None and only the release's name."""
        raise NotImplementedError

    def unnamed(self, record: Row, order: int) -> Any:
        """What tells the downloads of one title apart where a record has no `downloadId`: each is one of its own."""
        return order

    def finish_download(self, download: Row, records: list[Row]) -> None:
        """What a download says besides, from all its records."""

    def finish_block(self, block: Row, downloads: list[Row], titles: int) -> None:
        """What a block says besides. `titles` = how many titles the fullest of its downloads carries: a release can hold
        several, each has a block of its own and the size of the whole."""

    # --- blocks out of records ---

    def _download(self, records: list[Row]) -> Row:
        """One download out of its records: each carries the size and the rest of the whole."""
        first = records[0]
        size = max(0, integer(first.get("size")) or 0)
        grabbed = min(max(size - (integer(first.get("sizeleft")) or 0), 0), size)
        state = _state(first)
        download = {
            **self.title(first), "state": state, "size_bytes": size, "grabbed": grabbed, "percent": _percent(grabbed, size),
            "seconds_left": seconds(first.get("timeleft")) if state == "downloading" else None,
            "client": str(first.get("downloadClient") or ""), "protocol": str(first.get("protocol") or ""), **_release(first),
        }
        self.finish_download(download, records)
        return download

    def _block(self, by_download: dict[Any, list[Row]], titles_of: Counter[Any]) -> Row:
        """One title: the overall progress of its downloads and the downloads themselves."""
        downloads = [self._download(records) for records in by_download.values()]
        states = [d["state"] for d in downloads]
        size, grabbed = sum(d["size_bytes"] for d in downloads), sum(d["grabbed"] for d in downloads)
        times = [d["seconds_left"] for d in downloads if d["seconds_left"] is not None]
        block = {
            **self.title(next(iter(by_download.values()))[0]), "count": len(downloads),
            "state": next((state for state in STATE_PRIORITY if state in states), states[0]),
            "size_bytes": size, "grabbed": grabbed, "percent": _percent(grabbed, size), "seconds_left": max(times, default=None),
            # What downloads and from where: in the block only when all its downloads agree (the window has each).
            **{key: _agreed(d[key] for d in downloads) for key in ("client", "protocol", "quality", "indexer")},
            "languages": list(_agreed((tuple(d["languages"]) for d in downloads), ())),
        }
        self.finish_block(block, downloads, max(titles_of[key] for key in by_download))
        return {**block, "downloads": sorted(downloads, key=_sort_key)}

    def blocks(self, records: list[Row]) -> list[Row]:
        """The queue by titles, sorted for the card: one block per title with the overall progress and a breakdown.

        A block's progress = the downloaded bytes of all its downloads / their size. The time left is the
        longest of those downloading (when everything will be done). The state is the first of
        STATE_PRIORITY that at least one download has.
        """
        by_title: dict[Any, dict[Any, list[Row]]] = {}          # title -> download -> its records
        for order, record in enumerate(r for r in records if isinstance(r, dict)):
            title_id = self.title(record)["title_id"]
            # An unpaired record is a title of its own.
            downloads = by_title.setdefault(("release", order) if title_id is None else title_id, {})
            downloads.setdefault(str(record.get("downloadId") or "") or ("unnamed", self.unnamed(record, order)), []).append(record)
        titles_of = Counter(key for downloads in by_title.values() for key in downloads)
        return sorted((self._block(downloads, titles_of) for downloads in by_title.values()), key=_sort_key)

    def fill_indexers(self, records: list[Row]) -> list[Row]:
        """The indexer a queue record lacks (older versions send none) from the history: the grab with the same
        download id. One query for the whole queue, run in a thread; Blackhole's grabs have no download id in the history:
        nothing is found for them."""
        wanted = sorted({str(r["downloadId"]) for r in records if _lacks_indexer(r)})
        if not wanted:
            return records
        found = {row["download_id"]: row["indexer"] for row in db.query_all_in(
            f"SELECT download_id, indexer FROM {self.table} WHERE indexer <> '' AND download_id IN ({{}})"
            " ORDER BY happened_at, arr_id", wanted)}     # the newest record of an id wins (a grab; a failure names the same)
        return [dict(r, indexer=found[str(r["downloadId"])]) if _lacks_indexer(r) and str(r["downloadId"]) in found else r
                for r in records]

    # --- reading ---

    async def _load(self, url: str, key: str, fingerprint: str) -> Remembered:
        """Read the queue (after sending the refresh command, if due), remember the result and return it."""
        now = self.now()
        with self._lock:
            when, downloading = self.last
            previous_error = self.memory is not None and self.memory[3] is not None
            # Only when something downloaded at the last read (and that was not long ago) - the first read
            # and reads after a calm go without the command. Otherwise with every read: thanks to the memory
            # they are at least TTL seconds apart, and the limit here only guards two reads at once (the
            # page's thread and the slice's loop). A FAST_REFRESH limit would not do: the browser asks every
            # FAST_REFRESH seconds measured on its side, the request arrives a few milliseconds earlier or
            # later - and every second command would drop out.
            downloading_lately = downloading and now - when <= CALM_REFRESH
            send = downloading_lately and now - self.last_command >= TTL
            if send:
                self.last_command = now
        state: Row = {"available": False, "blocks": [], "more_count": 0, "incomplete": False, "live": False}
        error: ServiceError | None = None
        try:
            client = self.client(url, key, timeout=LIVE_TIMEOUT)
        except self.failure as exception:              # an invalid stored address or key
            error = exception
        else:
            async with client as c:
                # The command beside the read, not before it: the app refreshes in the background anyway (this read
                # does not wait for it), and in a row a hung app would cost the card two time limits.
                answers = await asyncio.gather(c.whole_queue(), *([c.refresh_downloads()] if send else []),
                                               return_exceptions=True)
                if len(answers) > 1 and isinstance(answers[1], BaseException):
                    try:
                        raise answers[1]       # an error of the program goes on; the app's error is only logged
                    except self.failure as exception:  # the command is only a nudge - it does not stop reading the queue
                        log.debug("the command to refresh downloads in %s failed: %s", self.name, exception)
                try:
                    if isinstance(answers[0], BaseException):
                        raise answers[0]
                    queue = answers[0]
                    every = self.blocks(await asyncio.to_thread(self.fill_indexers, queue["records"]))
                except self.failure as exception:
                    error = exception
                except (ValueError, TypeError, AttributeError, ArithmeticError) as exception:
                    # A queue of an unexpected shape is the app's error like any other (the live state in
                    # its live.py takes it the same way): the card says the app does not answer, the page does
                    # not go down.
                    error = self.failure("{reason}", reason=str(exception))
                else:
                    state = {"available": True, "blocks": every[:MAX_BLOCKS], "more_count": max(0, len(every) - MAX_BLOCKS),
                             "incomplete": queue["total"] > len(queue["records"]),
                             "live": any(block["state"] == "downloading" for block in every)}
                    self.titles = {block["title_id"]: block for block in every if block["title_id"] is not None}
        with self._lock:
            # The first error after a read that saw a download keeps the fast rhythm: one answer slower than the
            # short limit must not stop the live card for a minute. A second error in a row is calm again.
            self.last = (self.now(), state["live"] or (error is not None and downloading_lately and not previous_error))
        self.memory = (self.now(), fingerprint, state, error)
        return self.memory

    async def state(self) -> Row:
        """What the app downloads now: `{"available", "error", "blocks", "more_count", "incomplete", "live", "refresh"}`.

        `live` = at least one download runs; `refresh` = in how many seconds the card is to ask again
        (FAST_REFRESH while downloading, else CALM_REFRESH). An unavailable app does not bring the page
        down: `available: False` and the error (without the key, translated on every read - the memory is
        shared by every language).
        """
        url, key = db.get_settings_together(f"{self.prefix}_url", f"{self.prefix}_api_key")
        fingerprint = settings_fingerprint(url, key)
        known = self.memory
        # A success holds TTL seconds. An error CALM_REFRESH: the card asks an unavailable app only once a
        # minute anyway, and without it a stuck app would cost a wait on every page load - except the first error
        # during a download, which holds FAST_REFRESH (a single slow answer, see _load). A change of the
        # address or the key in Settings bypasses the memory at once (`fingerprint`).
        hold = TTL if known is None or known[3] is None else (FAST_REFRESH if self.last[1] else CALM_REFRESH)
        if not (known and known[1] == fingerprint and self.now() - known[0] < hold):
            task = self._loading.get(fingerprint)
            if task is None or task.done() or task.get_loop() is not asyncio.get_running_loop():
                task = self._loading[fingerprint] = asyncio.ensure_future(self._load(url, key, fingerprint))
            known = await asyncio.shield(task)
        _, _, state, error = known
        fast = state["live"] or (error is not None and self.last[1])      # downloading, or the first error during it
        return {**state, "error": error.translated() if error else "", "refresh": FAST_REFRESH if fast else CALM_REFRESH}
