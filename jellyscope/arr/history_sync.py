"""The sync of an app's history into the database: what every app that downloads into a library does the same way.

An app's history is a list of events: a grab, an import into the library, a failure, a deletion and a renaming of a file.
The statistics are computed from its copy in the database - asking the app on every page view would be slow, and the older
records would be lost once the app itself purges them.

The first time the whole history is fetched, then only the new part: since the last successful sync minus an hour
(`OVERLAP`), and never later than the newest event there is - its time is by the app's own clock, which can be hours off
(`_since`). Writing is an upsert by the record's id, so what comes again doubles nothing - it only rewrites the same rows.

An app installed anew, or restored from its older backup, counts its records from a smaller number again. The same number
with another time is another event: the one stored under it moves to a number below zero and stays (`write`) - the app does
not have it any more, this is its only copy.

An app is a subclass of `HistorySync` in its own `sync.py`: it says what a record is as a row of its table and which events
are news for the webhooks, and hands over its modules `titles` and `posters` for the end of a sync. This file names no app
and no app's table - it gets both as values (guarded by tests/test_arr_tree.py).
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta
from types import ModuleType
from typing import Any

import httpx

from .. import db, i18n
from ..jellyfin import digits_only
from ..services import (
    SYNC_ALREADY_RUNNING,
    HttpClient,
    count_wanted,
    integer,
    numbers_below_zero,
    read_state,
    settings_fingerprint,
    utc_time,
    write_state,
)

log = logging.getLogger("jellyscope.arr")

Row = dict[str, Any]

BEGINNING = "2000-01-01T00:00:00Z"   # "from the beginning" (an invalid sync mark)
OVERLAP = timedelta(hours=1)
# How far before the newest event stored it asks at the latest (_since). Both times are by the app's clock, so a minute is
# enough - an hour would bring the last hour of a big import again and again as long as nothing new happens.
OVERLAP_BY_ITS_CLOCK = timedelta(minutes=1)
# A gap since the last sync longer than this is read page by page (_page_by_page), not in one answer.
LONG_GAP = timedelta(days=2)
PAGES_STUCK = ("{name} answered the same page of its history again, or without totalRecords; the sync did not "
               "move its mark.")
# A page without its records (an error body with 200): the read used to end quietly and the mark moved past the
# whole gap (the final review of 14 Dec 2026).
NO_RECORDS = "{name} answered a page of its history without its records; the sync did not move its mark."
KEEPS_CHANGING = "The history of {name} kept changing while it was being read. The next sync will try again."
SYNC_RUNNING = "{name} sync is running right now, the downloaded data cannot be deleted yet. Try again in a moment."
# How many times the pages are read from the first one again when something disappears from the history meanwhile.
ATTEMPTS = 3
# The page size of the first sync (the whole history): about 3.5 MB of JSON.
PAGE_SIZE = 1000
# A safeguard against an endless loop, should the app page differently: 10 million records.
MAX_PAGES = 10_000

# Enumerations the API sends as a number in a string (protocol "1") or as a name.
PROTOCOLS = {"0": "", "1": "usenet", "2": "torrent", "unknown": "", "usenet": "usenet", "torrent": "torrent"}
SOURCES = ("Unknown", "Rss", "Search", "UserInvokedSearch", "InteractiveSearch", "ReleasePush")


# ---------------------------------------------------------------------------
# A record of the history as a row
# ---------------------------------------------------------------------------

def number(value: Any) -> int | None:
    """A number, even when it came as a string ("178129"). Nonsense = unknown (None)."""
    return integer(value, None)


def text(value: Any) -> str:
    return "" if value is None else str(value)


def source(value: Any) -> str:
    name = text(value)
    if digits_only(name):
        order = int(name)
        return SOURCES[order] if order < len(SOURCES) else ""
    return name


def shared_columns(record: Row) -> Row:
    """What a record of any app's history says in the same words. The title, its parts and the rest is the app's own."""
    data = record.get("data") or {}
    quality = (record.get("quality") or {}).get("quality") or {}
    return {
        "arr_id": number(record.get("id")),
        "event_type": text(record.get("eventType")),
        "happened_at": utc_time(record.get("date")),
        "quality": text(quality.get("name")),
        "size_bytes": number(data.get("size")),
        "indexer": text(data.get("indexer")),
        "release_group": text(data.get("releaseGroup")),
        "protocol": PROTOCOLS.get(text(data.get("protocol")).lower(), ""),
        "source": source(data.get("releaseSource")),
        # `reason` belongs to a deleted file, a failed download says why in `message`.
        "reason": text(data.get("reason") or data.get("message")),
        "download_id": record.get("downloadId") or None,
    }


# ---------------------------------------------------------------------------
# The sync
# ---------------------------------------------------------------------------

class HistorySync:
    """The history of one app; one object per app, made in its `sync.py`."""

    # What the app says about itself.
    name: str                               # how it calls itself
    prefix: str                             # its settings start with it: <prefix>_url, <prefix>_last_sync, <prefix>_state
    table: str                              # its history; `arr_id` is the record's number in the app
    columns: tuple[str, ...]                # of the table, `arr_id` first
    client: type[HttpClient]
    titles: ModuleType                      # its titles.py: the list of titles, by which the cards link into the library
    posters: ModuleType                     # its posters.py: the provisional posters of what is still downloading
    # The records sent to the webhooks (webhooks/sources.arr_history), beside the failed downloads: a finished download
    # moved into the library, and those of its single files where the download's own record carries no size.
    imported: frozenset[str]
    files: frozenset[str] = frozenset()
    # What is stored of a record. A history read by an older version is read once more as a whole (what the app still has).
    version: str = ""

    def __init__(self) -> None:
        # Is the app "busy" right now? Its sync runs, or its downloaded data is being deleted. The button "Sync now", the
        # scheduled task and the deletion can meet - the second one is refused. No lock: only code in the asyncio loop
        # reads and changes it (never a thread) and there is no `await` between the check and the change.
        self.running = False
        self.failure = self.client.error_class              # the app's error
        # ON CONFLICT ... DO UPDATE works in SQLite and PostgreSQL alike. `excluded` is the row just tried to be inserted.
        # Everything but the key is rewritten: the app may have filled in the name meanwhile (the title was added again)
        # and the old row would otherwise keep the release's name.
        self._upsert = (f"INSERT INTO {self.table} ({', '.join(self.columns)}) VALUES ({', '.join('?' * len(self.columns))})"
                        " ON CONFLICT (arr_id) DO UPDATE SET "
                        + ", ".join(f"{column} = excluded.{column}" for column in self.columns[1:]))

    # --- what the app adds ---

    def row(self, record: Row) -> Row:
        """One record of the history as a row of the table: every column of `columns`."""
        raise NotImplementedError

    def recognise(self, answered: str) -> bool:
        """Is it this app that answers at the address (`answered` = its appName)?"""
        return answered.lower() == self.name.lower()

    def forget(self) -> None:
        """What else is deleted together with the history and the list of titles."""

    # --- reading ---

    def _key(self, what: str) -> str:
        return f"{self.prefix}_{what}"

    def _since(self) -> tuple[str | None, bool]:
        """(since when to ask, is it read page by page). Since = the last successful sync minus OVERLAP, None = the first
        time (the whole history). Page by page goes the whole history, and what came in a LONG_GAP or since a mark that
        cannot be read (A6-02).

        Never later than the newest event stored: the mark is by our clock, the events by the app's. One that is two hours
        behind (local time taken for UTC) dates everything before the mark - the syncs brought nothing for ever and said
        "ok"; and so did a mark written while our own clock was ahead (the audit of 22 Dec 2026).
        """
        mark = db.get_setting(self._key("last_sync"), "")
        if not mark or db.get_setting(self._key("history_version"), "") != self.version:
            return None, True
        try:
            last = datetime.strptime(mark, db.TIME_FORMAT)
        except ValueError:
            return BEGINNING, True
        since = last - OVERLAP
        newest = db.query_value(f"SELECT MAX(happened_at) FROM {self.table} WHERE arr_id > 0", default="")
        if newest:
            since = min(since, datetime.strptime(newest, db.TIME_FORMAT) - OVERLAP_BY_ITS_CLOCK)
        return since.strftime("%Y-%m-%dT%H:%M:%SZ"), abs(datetime.strptime(db.utcnow(), db.TIME_FORMAT) - last) > LONG_GAP

    def _rows(self, records: Any) -> list[Row]:
        """Valid history records as rows of the table (without an id or a date they are dropped)."""
        if not isinstance(records, list):
            raise self.failure("{name} returned something other than a list on history/since.", name=self.name)
        rows = [self.row(r) for r in records if isinstance(r, dict)]
        return [r for r in rows if r["arr_id"] is not None and r["happened_at"]]

    async def _page_by_page(self, client: Any, since: str | None) -> tuple[int, int, set[Any]]:
        """The history page by page, each written at once. Returns (new, total, the ids of the titles written) - the titles
        go to the list of titles like those of one answer (the final review of 14 Dec 2026).

        since=None (the first sync): the whole history, oldest first, so what the app writes meanwhile arrives at the end
        and nothing is skipped. A `since` (a long gap, audit 14 Dec 2026, A6-02): newest first, until a record older
        than it - history/since would bring the whole gap in one answer. Converting JSON into rows and writing them run
        in a thread - a big history must not stop serving the other pages.

        A full page that brings no record not seen in this run (the app repeats a page), or one without totalRecords,
        is an error: the mark must not move past what was never read (A6-03).

        When the count of all records drops between two pages, something disappeared from the history (a deleted title
        takes its history along) and what follows moved forward: a piece was never read. So it is read from the first page
        again - what is stored already is only rewritten.
        """
        new = total = page = attempt = 0
        before: int | None = None                        # totalRecords of the previous page
        seen_ids: set[Any] = set()
        titles: set[Any] = set()
        floor = utc_time(since) or ""                   # as `happened_at` is stored; "" = everything
        while page < MAX_PAGES:
            page += 1
            answer = await client.history_page(page, PAGE_SIZE, newest_first=since is not None)
            records = answer.get("records") if isinstance(answer, dict) else None
            if not isinstance(records, list):
                raise self.failure(NO_RECORDS, name=self.name)
            count = answer.get("totalRecords")
            count = count if isinstance(count, int) and not isinstance(count, bool) else None
            if count is not None and before is not None and count < before:
                attempt += 1
                if attempt >= ATTEMPTS:
                    raise self.failure(KEEPS_CHANGING, name=self.name)
                total, page, before, seen_ids = 0, 0, None, set()
                continue
            before = count
            rows = await asyncio.to_thread(self._rows, records)
            fresh = [r for r in rows if r["arr_id"] not in seen_ids]
            seen_ids.update(r["arr_id"] for r in rows)
            wanted = [r for r in fresh if r["happened_at"] >= floor]
            new += await asyncio.to_thread(self.write, wanted)
            total += len(wanted)
            titles.update(r["title_id"] for r in wanted)
            if len(records) < PAGE_SIZE or len(wanted) < len(fresh):
                break
            if not fresh or count is None:
                raise self.failure(PAGES_STUCK, name=self.name)
            if page * PAGE_SIZE >= count:
                break
        return new, total, titles

    # --- writing ---

    def count(self) -> int:
        """How many records of the app's history are downloaded."""
        return int(db.query_value(f"SELECT COUNT(*) FROM {self.table}") or 0)

    def write(self, rows: list[Row]) -> int:
        """Upsert in one transaction. Returns how many rows were added (not rewritten).

        What was added is told by the ids not yet in the table - a query by the primary key. Formerly
        every row was counted before and after the write, with the first sync of a big history twice for
        every page.

        A record never changes its time. A stored one with the number of a new record and another time is from before
        the app was installed anew (or restored from its backup): it moves below zero and the new one takes the number -
        written over, the old history was gone for good and the new downloads were no news for the webhooks. The app's
        titles have other numbers then too: their list is fetched at once.
        """
        if not rows:
            return 0
        stored = {r["arr_id"]: r["happened_at"] for r in db.query_all_in(
            f"SELECT arr_id, happened_at FROM {self.table} WHERE arr_id IN ({{}})", [r["arr_id"] for r in rows])}
        earlier = {r["arr_id"] for r in rows if stored.get(r["arr_id"], r["happened_at"]) != r["happened_at"]}
        with db.connect() as conn:
            if earlier:
                conn.executemany(f"UPDATE {self.table} SET arr_id = ? WHERE arr_id = ?",
                                 numbers_below_zero(conn, self.table, "arr_id", list(earlier)))
            conn.executemany(self._upsert, [tuple(r[column] for column in self.columns) for r in rows])
        if earlier:
            log.warning("%s counts its records from a smaller number again (installed anew, or restored from a backup): "
                        "%s stored records keep a number of their own", self.name, len(earlier))
            db.set_setting(self.titles.MARK_KEY, "")
        from ..webhooks import sources as webhook_sources     # here: an app's package loads nothing else

        added = [r for r in rows if r["arr_id"] not in stored or r["arr_id"] in earlier]
        webhook_sources.arr_history(self.prefix.removeprefix("arr_"), added, self.imported, self.files)
        return len({r["arr_id"] for r in added})

    # --- a run ---

    def is_running(self) -> bool:
        """Is the app's sync running now? (Deleting the downloaded data waits for it.)"""
        return self.running

    def state(self) -> Row:
        """The last sync: when (UTC), the result ("ok" / "error" / ""), how many arrived, the error (translated)."""
        return read_state(self._key("state"))

    async def _fetch(self, transport: httpx.AsyncBaseTransport | None) -> dict[str, int]:
        url, key = db.get_settings_together(self._key("url"), self._key("api_key"))
        if not url or not key:
            raise self.failure("{name} has no address or API key filled in.", name=self.name)
        # The mark is the start of the sync, not its end: what the app writes during the fetch comes next
        # time (and the overlap covers it anyway).
        started = db.utcnow()
        since, in_pages = await asyncio.to_thread(self._since)
        async with self.client(url, key, transport=transport) as client:
            # Before anything is fetched (the same error as the connection test): another app at the address would give
            # a history of something else, and it would be written into the table.
            answered = str((await client.status()).get("appName") or "")
            if not await asyncio.to_thread(self.recognise, answered):
                raise self.failure("{other} answers at this address, not {name}.", other=answered or "?", name=self.name)
            if in_pages:
                new, total, seen = await self._page_by_page(client, since)
            else:
                # The increment (an hour and a bit) is small: one answer. Converting and writing are
                # blocking work - in a thread, so the web runs meanwhile.
                rows = await asyncio.to_thread(self._rows, await client.history_since(since))
                new, total = await asyncio.to_thread(self.write, rows), len(rows)
                seen = {r["title_id"] for r in rows}
            # After the history and without effect on it: whatever goes wrong in the list of titles (even something
            # nobody counted on), the history is fetched and the sync is to end well - otherwise the mark would not move
            # and the state would report an error for ever.
            try:
                await self.titles.sync_titles(client, seen)
                # Provisional posters of titles that have arrived in the library meanwhile (the card "Downloading").
                await asyncio.to_thread(self.posters.clean_up_posters)
            except Exception as error:      # noqa: BLE001 - see the comment above
                log.warning("could not process the titles of %s, the links will be filled in next time: %s: %s",
                            self.name, type(error).__name__, error)
        marks = {self._key("last_sync"): started} | ({self._key("history_version"): self.version} if self.version else {})
        await asyncio.to_thread(db.set_settings, marks)
        await asyncio.to_thread(write_state, self._key("state"), "ok", new)
        log.info("%s sync: %s new records of %s", self.name, new, total)
        return {"new_count": new, "total": total}

    async def synchronize(self, transport: httpx.AsyncBaseTransport | None = None) -> dict[str, int]:
        """Fetch the app's new history. Returns {"new_count", "total"}.

        An error is written into the state (and the exception goes on); the sync mark does not move on
        it, so the next time fetches what did not arrive this time too.
        """
        if self.running:
            raise self.failure(SYNC_ALREADY_RUNNING, name=self.name)
        self.running = True
        try:
            return await self._fetch(transport)
        except Exception as error:
            told = error if isinstance(error, self.failure) else self.failure("Sync failed: {reason}", reason=i18n.error_text(error))
            await asyncio.to_thread(write_state, self._key("state"), "error", 0, told)
            raise
        finally:
            self.running = False

    async def refresh_counts(self, transport: httpx.AsyncBaseTransport | None = None) -> None:
        """Count missing and cutoff for the live card (services.count_wanted, with the long limit) and store them.

        Called by the *Arr sync task after the history (registry.synchronize_all), in the background - not by "Sync now"
        in Settings, which waits for its result: a big library counts them for minutes (23. 11. 2026).
        """
        url, key = db.get_settings_together(self._key("url"), self._key("api_key"))
        if not url or not key:
            return
        async with self.client(url, key, transport=transport) as client:
            await count_wanted(self.prefix, client, settings_fingerprint(url, key))

    # --- deleting ---

    def _delete(self) -> int:
        """Delete the rows, the sync mark and the state. Called only while `running` is held.

        The mark goes first: a deletion cut short (a restart, a full disk) then means the whole history comes again. The
        other way round it left an empty table under a fresh mark, and the history never came back.
        """
        count = self.count()
        db.set_settings({self._key("last_sync"): "", self._key("state"): ""})
        with db.connect() as conn:
            conn.execute(f"DELETE FROM {self.table}")
        self.titles.delete_titles()
        self.forget()
        log.info("deleted the downloaded history of %s: %s records", self.name, count)
        return count

    async def delete_downloaded_data(self) -> int:
        """Delete the downloaded history in a thread and hold the sync's lock for that time. Returns the count of deleted
        rows. Refused during a sync.

        The next sync (if the app is still connected) fetches the whole history the app has again. What it has no more
        does not come back: it deletes the history of a title together with the title.

        The check "no sync running" and the locking happen in the asyncio loop without an `await` between
        them, so nothing fits in between. Without the lock a sync started during the deletion (the
        scheduler, the button) would fetch only the increment, the deletion would delete its rows and the
        mark under its hands, and it would then write a new mark - the whole history would never be
        fetched again.
        """
        if self.running:
            raise self.failure(SYNC_RUNNING, name=self.name)
        self.running = True
        try:
            return await asyncio.to_thread(self._delete)
        finally:
            self.running = False
