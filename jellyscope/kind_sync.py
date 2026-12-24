"""What the syncs of the libraries outside video share: music (music/sync.py) and books (books/sync.py).

Two modes in one task:

* **incremental** - items from the newest added, read only up to the first page where everything is known already, and
  the new ones whose files carry an old time. A few requests every hour;
* **full pass** - when none has run yet or FULL_PASS_EVERY has passed since the last one. Goes through everything, fixes
  changed names, and what Jellyfin did not show gets `missing = 1` (the row stays - history and charts would lose their
  names). When reading ends with an error, nothing is marked missing.

A kind is a `KindSync`: its tables, the settings its state is kept in and one run at a time. How an item of Jellyfin becomes
a row and what else a run does stays in the kind's own package.
"""
from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from . import db, i18n
from .jellyfin import JellyfinError
from .services import ServiceError, integer, read_state, write_state

FULL_PASS_EVERY = timedelta(hours=24)
# A task at a time every day starts a minute earlier or later than yesterday (when the scheduler's tick falls):
# without slack the full pass came about every other day (28. 11. 2026).
FULL_PASS_SLACK = timedelta(hours=1)

Row = dict[str, Any]


# ---------------------------------------------------------------------------
# Jellyfin items to rows
# ---------------------------------------------------------------------------

def text(value: Any) -> str:
    return str(value).strip() if isinstance(value, (str, int, float)) and not isinstance(value, bool) else ""


def genres(item: Row) -> str:
    names = item.get("Genres")
    return "|".join(text(g) for g in names if text(g)) if isinstance(names, list) else ""


def source(item: Row) -> Row:
    """The item's first file, {} when there is none."""
    sources = item.get("MediaSources")
    return sources[0] if isinstance(sources, list) and sources and isinstance(sources[0], dict) else {}


def image_tag(item: Row) -> str:
    tags = item.get("ImageTags")
    return text(tags.get("Primary")) if isinstance(tags, dict) else ""


def _marks(values: Any) -> str:
    return ", ".join("?" * len(values))


@dataclass
class KindSync:
    """The sync of one kind of content. `tables` are its tables with a `library_id`, the counted one first."""

    name: str                       # a translation key - the name shown in the UI
    key: str                        # its settings start with it: music_state, music_full_pass, music_vanished_libraries
    library_type: str               # Jellyfin's type of its libraries
    tables: tuple[str, ...]
    failure: type[ServiceError]
    already_running: str            # a sentence of its own, not services.SYNC_ALREADY_RUNNING ("Music sync" reads oddly in it)
    log: logging.Logger
    running: bool = False

    @property
    def full_pass_key(self) -> str:             # when the last full pass ran (UTC)
        return f"{self.key}_full_pass"

    @property
    def state_key(self) -> str:                 # the result of the last run (JSON, services.write_state)
        return f"{self.key}_state"

    @property
    def gone_key(self) -> str:                  # libraries with stored content the last run did not find in Jellyfin (JSON)
        return f"{self.key}_vanished_libraries"

    async def libraries(self, client: Any) -> set[str]:
        """The ids of Jellyfin's libraries of this kind."""
        return {text(library.get("ItemId")) for library in await client.virtual_folders()
                if isinstance(library, dict) and library.get("CollectionType") == self.library_type}

    # --- writing ---

    @staticmethod
    def write(table: str, rows: list[Row], keep: tuple[str, ...] = (), earliest: tuple[str, ...] = ()) -> None:
        """Upsert by id; an item that is back gets `missing` reset. A column of `keep` is not overwritten with '', one of
        `earliest` with a later value."""
        if not rows:
            return
        columns = list(rows[0])
        updated = ", ".join(f"{c} = CASE WHEN excluded.{c} <> '' THEN excluded.{c} ELSE {table}.{c} END" if c in keep
                            else f"{c} = CASE WHEN {table}.{c} < excluded.{c} THEN {table}.{c} ELSE excluded.{c} END" if c in earliest
                            else f"{c} = excluded.{c}" for c in columns[1:])
        with db.connect() as conn:
            conn.executemany(f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({_marks(columns)}) ON CONFLICT (id) DO UPDATE SET {updated}",
                             [tuple(r[c] for c in columns) for r in rows])

    @staticmethod
    def known_ids(table: str, ids: list[str]) -> set[str]:
        """Which of the items are here - not the missing ones: a library that is back after an outage would stop an
        incremental run at its first page, and only that page would come back."""
        return {r["id"] for r in db.query_all_in(f"SELECT id FROM {table} WHERE missing = 0 AND id IN ({{}})", ids)}

    def libraries_stored(self) -> set[str]:
        return {str(r["library_id"]) for table in self.tables
                for r in db.query_all(f"SELECT DISTINCT library_id FROM {table} WHERE missing = 0 AND library_id IS NOT NULL")}

    def _missing(self) -> int:
        return int(db.query_value(f"SELECT COUNT(*) FROM {self.tables[0]} WHERE missing = 1") or 0)

    def gone_libraries(self, current: set[str]) -> tuple[int, int]:
        """Libraries with stored content that Jellyfin no longer has: it is missing. Returns how many there are and how
        much was in them.

        A library is gone only when Jellyfin leaves it out **two runs in a row**: at its start (or with a token without
        rights) it returns an empty or incomplete list of libraries, and the section would vanish from the menu for an
        hour. The record of the last full pass is cleared: should a library come back, the next run is a full pass (an
        incremental one would stop at the first known page).
        """
        gone = self.libraries_stored() - current
        confirmed = sorted(gone & set(db.get_json(self.gone_key, [])))
        db.set_setting(self.gone_key, json.dumps(sorted(gone - set(confirmed))))
        if not confirmed:
            return 0, 0
        before = self._missing()
        with db.connect() as conn:
            for table in self.tables:
                conn.execute(f"UPDATE {table} SET missing = 1 WHERE missing = 0 AND library_id IN ({_marks(confirmed)})", tuple(confirmed))
        db.set_setting(self.full_pass_key, "")
        return len(confirmed), self._missing() - before

    def mark_missing(self, run: str, libraries: set[str]) -> int:
        """After a full pass: what Jellyfin did not show gets `missing = 1`. Returns how much of it.

        What this run saw has `synced_at` equal to `run` (its start with microseconds - two runs in one second do not
        mix). Only in the `libraries` it read: one Jellyfin left out of its list is not gone yet (gone_libraries).
        """
        before = self._missing()
        with db.connect() as conn:
            for table in self.tables:
                conn.execute(f"UPDATE {table} SET missing = 1 WHERE (synced_at IS NULL OR synced_at <> ?) AND library_id IN ({_marks(libraries)})",
                             (run, *sorted(libraries)))
        return self._missing() - before

    def full_pass_due(self) -> bool:
        try:
            last = datetime.strptime(db.get_setting(self.full_pass_key, ""), db.TIME_FORMAT).replace(tzinfo=UTC)
        except ValueError:
            return True
        return datetime.now(UTC) - last >= FULL_PASS_EVERY - FULL_PASS_SLACK

    # --- reading from Jellyfin ---

    async def walk(self, client: Any, library: str, item_types: str, table: str, full: bool, page_size: int, fields: str,
                   to_rows: Callable[[list[Row]], list[Row]], write: Callable[[str, list[Row]], None]) -> tuple[int, int]:
        """Walk one library page by page. Returns (read, new)."""
        read = new = start = 0
        if not full:
            items = await self._with_old_dates(client, library, item_types, table, fields)
            if items:
                await asyncio.to_thread(write, table, to_rows(items))
                read = new = len(items)
        while True:
            page = await client.items_page(start, page_size, item_types, None, library, sort_by="DateCreated,SortName",
                                           sort_order="Descending", fields=fields)
            items = [i for i in page.get("Items") or [] if isinstance(i, dict) and text(i.get("Id"))]
            if not items:
                return read, new
            # The database in a thread: the task runs in the server's main loop, a big library means hundreds of writes.
            known = await asyncio.to_thread(self.known_ids, table, [text(i["Id"]) for i in items])
            await asyncio.to_thread(write, table, to_rows(items))
            read += len(items)
            new += len(items) - len(known)
            start += len(items)
            total = integer(page.get("TotalRecordCount"), None)
            # An incremental run ends on the first page where everything was known already.
            if (not full and len(known) == len(items)) or (total is not None and start >= total):
                return read, new

    async def _with_old_dates(self, client: Any, library: str, item_types: str, table: str, fields: str) -> list[Row]:
        """New items whose files carry an old time (an album copied with its times kept): Jellyfin files them among those of
        years ago, where a walk from the newest does not come - but it knows when it wrote them. Asked since the last full
        pass; without this they came only with the next one (the audit of 22 Dec 2026)."""
        since = db.get_setting(self.full_pass_key, "")
        if not since:
            return []
        ids = await client.saved_since(since, library, item_types)
        here = await asyncio.to_thread(self.known_ids, table, ids)
        return await client.items_by_ids([item_id for item_id in ids if item_id not in here], fields)

    async def keep_known(self, client: Any, run: str, libraries: set[str]) -> None:
        """What a full pass did not see, but Jellyfin knows when asked by its id, is not missing: a file deleted while the
        library is read moves every later page by one, so another item is on none of them - and a page can come back empty."""
        for table in self.tables:
            unseen = [r["id"] for r in await asyncio.to_thread(
                db.query_all, f"SELECT id FROM {table} WHERE missing = 0 AND (synced_at IS NULL OR synced_at <> ?)"
                f" AND library_id IN ({_marks(libraries)})", (run, *sorted(libraries)))]
            there = [(run, text(i.get("Id"))) for i in (await client.items_by_ids(unseen) if unseen else [])]
            if there:
                await asyncio.to_thread(self._stamp, table, there)

    @staticmethod
    def _stamp(table: str, seen: list[tuple[str, str]]) -> None:
        with db.connect() as conn:
            conn.executemany(f"UPDATE {table} SET synced_at = ? WHERE id = ?", seen)

    # --- a run ---

    async def run(self, fetch: Callable[[], Awaitable[Row]]) -> Row:
        """One run of the sync at a time; its result or a Jellyfin error goes into the state, the error is raised too."""
        if self.running:
            raise self.failure(self.already_running)
        self.running = True
        try:
            result = await fetch()
        except JellyfinError as error:
            self.log.warning("%s sync failed: %s", self.name, error)
            await asyncio.to_thread(write_state, self.state_key, "error", 0, error)
            raise self.failure("{reason}", reason=i18n.error_text(error)) from error
        finally:
            self.running = False
        # The state even without a library of the kind: the administrator sees in Settings > Tasks that the run happened.
        await asyncio.to_thread(write_state, self.state_key, "ok", int(result.get("new_count", 0)))
        return result

    def state(self) -> Row:
        """The state of the last run (when, result, how many came, error) and the time of the last full pass."""
        return {**read_state(self.state_key), "full": db.get_setting(self.full_pass_key, "")}

    def pair_history(self, types: tuple[str, ...], type_sql: str) -> int:
        """Imported history whose item is a known one of this kind (and not a movie or an episode) gets its type (`type_sql`).

        That is a row without a type or with a wrong one: Jellystat's backup has no types and the import takes for a movie
        what names no series. First ids written with dashes are normalised to the form the tables have - the import does it
        only against items, where these are not. Only rows that would not pair change. Returns how many got the type.
        """
        table = self.tables[0]
        if not db.query_value(f"SELECT 1 FROM {table} LIMIT 1", default=None):
            return 0                    # a server without the kind pays nothing for this every hour
        bare = "LOWER(REPLACE(item_id, '-', ''))"
        with db.connect() as conn:
            conn.execute(f"UPDATE playback SET item_id = {bare} WHERE item_id LIKE '%-%' AND {bare} IN (SELECT id FROM {table})")
        with db.connect() as conn:
            return conn.execute(f"UPDATE playback SET item_type = {type_sql} WHERE (item_type IS NULL OR item_type NOT IN ({_marks(types)}))"
                                f" AND item_id IN (SELECT id FROM {table}) AND item_id NOT IN (SELECT id FROM items)", types).rowcount or 0
