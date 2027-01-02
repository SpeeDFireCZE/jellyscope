"""Working with the database.

The application can run on **SQLite** (the default, nothing to install) as well
as on **PostgreSQL** (when you already have one at home). The rest of the program
does not know about it, though - a query is written once in the SQLite dialect and
`dialect.translate()` translates it when needed. See [dialect.py](dialect.py).

There is no ORM here on purpose (a library that writes SQL for you). Jellyscope
is ninety per cent "ask the database a clever question and draw the answer" -
and that is exactly what SQL is good at. Learn it here, and you will know it
everywhere.

The whole module stands on one function: `connect()`. It opens a connection,
gives it to you, and when the block ends it closes it and saves the changes
itself (or rolls them back on an error).
"""

from __future__ import annotations

import asyncio
import importlib
import json
import logging
import os
import re
import sqlite3
import sys
import threading
import time
import unicodedata
import weakref
from contextlib import ExitStack, contextmanager
from datetime import datetime, UTC
from pathlib import Path
from typing import Any
from collections.abc import Iterator

from . import config as app_config
from . import dialect
from .i18n import SOURCE_LANGUAGE, TranslatableError, error_text, translate_with
from .config import BASE_DIR, load_config

log = logging.getLogger("jellyscope.db")

SCHEMA_SQLITE = Path(__file__).resolve().parent / "schema.sql"
SCHEMA_POSTGRES = Path(__file__).resolve().parent / "schema_postgres.sql"

# One time format in the whole application (see utcnow below).
TIME_FORMAT = "%Y-%m-%d %H:%M:%S"

DEFAULT_SETTINGS: dict[str, str] = {
    # --- the connection to Jellyfin -------------------------------------------
    # It used to be in .env. Now it is set from the web, so the user does not
    # have to touch a file and restart. The values from .env only serve as the
    # first filling at the very first start (see seed_from_env).
    "jellyfin_url": "",
    "jellyfin_api_key": "",
    # Interface language - English for a new installation. An existing one has its choice
    # stored already (the defaults below fill in only what is missing).
    "ui_language": "en",
    # 'jellyfin' = take technical data from the Jellyfin API (always works, fewer details)
    # 'ffprobe'  = analyse the files on the disk directly (more accurate, needs access)
    "tech_source": "jellyfin",
    # How often to ask Jellyfin what is playing right now (in seconds).
    "poll_interval": "10",
    # When the library is synchronised every day (local time "HH:MM").
    #
    # By default a time, not an interval: a night task that goes through the
    # whole library, and a time does not drift with manual runs. The
    # administrator may switch it to an interval (task_sync_mode). See tasks.py.
    "library_sync_time": "03:30",
    # How often to look for newly added titles. The task costs a few calls to
    # Jellyfin (one per library), so it can run often.
    #
    # It sets the border of "what is new" by itself from the last known
    # title, not from this interval - see scanner.sync_recent(). The interval
    # only says HOW OFTEN to ask, not HOW FAR back to look.
    "recent_sync_minutes": "15",
    "task_recent_enabled": "1",
    # Path to the ffprobe program. Empty = look in PATH.
    "ffprobe_path": "",
    # Rewriting paths, when Jellyfin sees the files elsewhere than Jellyscope.
    "path_mappings": "[]",
    # How many files to analyse at once.
    "ffprobe_concurrency": "3",

    # --- scheduled tasks (see tasks.py) ---------------------------------------
    # The Jellyfin version we saw last, and the manual choice of the
    # generation ("auto" / "12" / "10"). They decide what makes sense to
    # send to the server - see jellyfin.headers().
    "jellyfin_version": "",
    "jellyfin_generation": "auto",
    "task_sync_enabled": "1",
    "task_backup_enabled": "0",
    # Deleting data never starts on its own - see purge.py.
    "task_purge_enabled": "0",
    "history_retention_days": "365",
    # How many items a card lists right away before hiding the rest in a window.
    # A higher number = more to see without clicking, but the card grows and
    # pushes everything below it down. See web._context() and the templates
    # _now_playing.html and languages.html.
    "ui_max_streams": "10",
    "ui_max_viewers": "10",
    # And the same for a narrow screen - less fits there, see web._limits().
    "ui_max_streams_mobile": "3",
    "ui_max_viewers_mobile": "5",
    # Table rows on the Insights page (unused space, transcodes...).
    # They used to have 15 to 25 rows fixed, and the card next to them stayed empty.
    "ui_max_rows": "10",
    "ui_max_rows_mobile": "5",
    # Tables on the *Arr and Seerr pages have their own counts (web.TABLE_LIMITS).
    "ui_max_rows_arr": "10",
    "ui_max_rows_arr_mobile": "5",
    "ui_max_rows_seerr": "10",
    "ui_max_rows_seerr_mobile": "5",
    "ui_max_rows_music": "10",
    "ui_max_rows_music_mobile": "5",
    # How the map on the Network page zooms. "click" as the default on
    # purpose: the wheel over the map would otherwise stop the page from
    # scrolling and you would get stuck at the map. See web._limits() and base.html.
    "ui_map_zoom": "click",
    "ui_map_base": "drawn",
    # The look of the application: "new" (Jellyfin's colours) or "classic" (the
    # original blue on a neutral background). It is not just another palette - the
    # classic one also brings back flat cards, dots on badges and the number above
    # the curve instead of next to it. See the end of style.css and web._context().
    "ui_skin": "new",
    # The default page (navigation.default_page_url): "video", "music" or "dashboard".
    # Empty = never chosen (an installation from before the menu by sections): the custom
    # dashboard when it has something to show, otherwise Movies & series - as before.
    "ui_default_page": "",
    # The application's time zone (e.g. "Europe/Prague"). Empty = the system's
    # zone. It decides the time the data are shown in and how days are split
    # in the charts - see formatting.zone() and web.lifespan().
    "app_timezone": "",
    "task_tidy_enabled": "1",
    # Synchronising the *Arr history (Sonarr, Radarr): on, so a connected
    # app is downloaded by itself. Without a connected app it does nothing.
    "task_arr_enabled": "1",
    # Synchronising requests from Seerr: the same - without a connected Seerr it does nothing.
    "task_seerr_enabled": "1",
    "task_music_enabled": "1",
    "task_books_sync_enabled": "1",
    # Between the sync (03:30) and the backup (04:30): tidying works with
    # what the sync has just downloaded, and the backup should already store
    # the tidied data.
    "task_tidy_time": "04:00",
    # Rotating the logs: every day at this time it checks whether
    # `logrotate_days` has passed; it keeps `logrotate_count` old logs (applog.rotate).
    "task_logrotate_enabled": "1",
    "task_logrotate_time": "00:05",
    "logrotate_days": "7",
    "logrotate_count": "4",
    # The backup is a night task too - the same reason as for the sync.
    # A little after it, so they do not get into each other's lock.
    "task_backup_time": "04:30",
    "task_purge_time": "04:45",
    "backup_path": "",
    "backup_keep": "7",
    # Empty = Jellyscope finds pg_dump itself and picks a version that is
    # enough for the server. See tasks._choose_pg_dump().
    "pg_dump_path": "",
}


# Settings the application no longer uses.
#
# A new value is added at start by itself (see init_db), but the old one
# stays lying in the table forever - and whoever looks into the database
# searches in vain for why nothing follows it. So they are deleted at start.
#
# A key belongs on the list only once it is nowhere in the code any more.
DROPPED_SETTINGS = (
    # The log file is always English and the Log page shows it in the reader's language (21. 11. 2026).
    "log_language",
    # Analysing files stopped being a task of its own - it is part of the
    # sync and follows the source of data. See tasks.py.
    "task_tech_enabled",
    "task_tech_minutes",
    # The library sync and the backup are planned for a time, not an interval.
    "library_sync_minutes",
    "task_backup_minutes",
    # Checking for a new version is a task like any other - it is switched on in Tasks.
    # The value is carried over to `task_updates_enabled` at start, see init_db.
    "update_check_enabled",
)


def utcnow() -> str:
    """The current time in UTC as text.

    We always store time in UTC and always in the same format. Once you start
    mixing time zones or formats, sorting by time stops making sense and you
    spend a week looking for why.

    The format "2026-08-12 09:47:00" (with a space, not a T) is no accident -
    both SQLite and PostgreSQL understand it when the text is cast to a time.
    """
    return datetime.now(UTC).strftime(TIME_FORMAT)


# ---------------------------------------------------------------------------
# Connection settings
# ---------------------------------------------------------------------------

_db_config: dialect.DatabaseConfig | None = None


def database_config(reload: bool = False) -> dialect.DatabaseConfig:
    """Which database we stick to. Read once at start."""
    global _db_config
    if _db_config is None or reload:
        app = load_config()
        if app.demo_mode:
            # The demo saves nothing, so a saved choice (data/database.json) belongs to a real installation in the
            # same folder - `python demo.py` next to a PostgreSQL one took its database and wiped the history
            # (audit 14 Dec 2026, A9-01). The demo keeps to its own SQLite file.
            _db_config = dialect.DatabaseConfig(kind=dialect.SQLITE, path=str(app.database_path))
        else:
            try:
                _db_config = dialect.load_config(BASE_DIR, str(app.database_path))
            except dialect.UnreadableConfig as error:
                raise DatabaseUnavailable([(
                    # Not "delete it": on a PostgreSQL installation that is a new, empty SQLite database with
                    # /setup open to the first visitor (the final review of 14 Dec 2026).
                    "The database settings cannot be read ({error}). Fix data/database.json and restart. Do not "
                    "delete it: without it the application starts on a new, empty SQLite database, not on your "
                    "data.", {"error": str(error)})]) from error
    return _db_config


def current_dialect() -> str:
    return dialect.POSTGRES if database_config().is_postgres else dialect.SQLITE


# The columns of a table on PostgreSQL (name and type, in the table's order).
# Only in the schema Jellyscope creates its tables in (`current_schema()`): a database can have more
# schemas, and a table of the same name in another one is not ours. Without that condition the columns
# of both would merge, and a table that is only elsewhere would look as if it existed.
_POSTGRES_COLUMNS = ("SELECT column_name, data_type FROM information_schema.columns"
                     " WHERE table_schema = current_schema() AND table_name = ? ORDER BY ordinal_position")


# ---------------------------------------------------------------------------
# A common interface over both databases
# ---------------------------------------------------------------------------

def _without_nul(params: Any) -> tuple[Any, ...]:
    """The parameters without the character PostgreSQL's text cannot hold (SQLite takes it). One in the title a player
    reports stopped the collecting of everybody's plays, one in a file's name the library sync (the audit of 22 Dec 2026)."""
    return tuple(value.replace("\x00", "") if isinstance(value, str) and "\x00" in value else value for value in params)


class Connection:
    """A wrapper that behaves the same outwardly for SQLite and PostgreSQL.

    It does three things:
      1. translates SQL into the dialect of the target database,
      2. unifies the interface (psycopg has no `executemany` on the connection),
      3. returns rows so they can be read by the column's name.
    """

    def __init__(self, raw: Any, kind: str) -> None:
        self._raw = raw
        self.kind = kind

    @property
    def is_postgres(self) -> bool:
        return self.kind == dialect.POSTGRES

    def execute(self, sql: str, params: Any = ()) -> Any:
        query = dialect.translate(sql, self.kind)
        if self.is_postgres:
            cursor = self._raw.cursor()
            # An empty tuple, not None - even when the query has no parameters.
            #
            # The translation doubles percent signs (`LIKE '%cs%'` -> `LIKE '%%cs%%'`),
            # because psycopg reads `%` as the start of a placeholder. Back to one
            # percent sign they are put only by psycopg - but it does that only
            # when it gets some parameters. With `None` the query would go out
            # with the doubled percent signs and look for the text "%cs%" literally.
            cursor.execute(query, _without_nul(params))
            return cursor
        return self._raw.execute(query, params)

    def executemany(self, sql: str, rows: Any) -> Any:
        query = dialect.translate(sql, self.kind)
        if self.is_postgres:
            cursor = self._raw.cursor()
            cursor.executemany(query, [_without_nul(r) for r in rows])
            return cursor
        return self._raw.executemany(query, rows)

    def executescript(self, script: str) -> None:
        """Runs a whole schema file."""
        if self.is_postgres:
            # psycopg handles several statements in one call when there are
            # no parameters - and the schema has none.
            self._raw.cursor().execute(script)
        else:
            self._raw.executescript(script)

    def insert_returning_id(self, sql: str, params: Any = ()) -> int:
        """Inserts a row and returns its new id.

        SQLite has `cursor.lastrowid` for it, PostgreSQL `RETURNING id`.
        The difference is hidden here, so the rest of the program does not have to know about it.
        """
        if self.is_postgres:
            cursor = self.execute(sql.rstrip().rstrip(";") + " RETURNING id", params)
            row = cursor.fetchone()
            if row is None:
                return 0
            # The branch is for PostgreSQL only, and that returns a dict -
            # no reason to read by position here.
            return int(row["id"])

        cursor = self.execute(sql, params)
        return int(cursor.lastrowid or 0)

    def commit(self) -> None:
        self._raw.commit()

    def rollback(self) -> None:
        self._raw.rollback()

    def close(self) -> None:
        self._raw.close()

    def table_columns(self, table: str) -> dict[str, str]:
        """The table's columns in its order: {name: type}. Empty = there is no such table. On PostgreSQL only in our
        schema, see `_POSTGRES_COLUMNS`."""
        if self.is_postgres:
            return {row["column_name"]: row["data_type"] for row in self.execute(_POSTGRES_COLUMNS, (table,)).fetchall()}
        return {row["name"]: row["type"] or "TEXT" for row in self._raw.execute(f"PRAGMA table_info({table})").fetchall()}


def _lock_against_1_8(conn: Any) -> None:
    """The view that stops a start of 1.8.x on this database (schema_names.LOCK_VIEW says why).

    Made only when nothing of that name is there: a table of that name would be an unconverted bin, and
    the conversion before init_db has renamed it by then.
    """
    from . import schema_names

    name = schema_names.LOCK_VIEW
    if conn.is_postgres:
        found = conn.execute("SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
                             " WHERE c.relname = ? AND n.nspname = current_schema()", (name,)).fetchone()
    else:
        found = conn.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (name,)).fetchone()
    if not found:
        conn.execute(f"CREATE VIEW {name} AS SELECT CAST('Jellyscope 1.9.0 or newer' AS TEXT) AS database_of")


# ---------------------------------------------------------------------------
# Connection pool (PostgreSQL only)
# ---------------------------------------------------------------------------
#
# SQLite is a file on the disk - opening it costs a fraction of a millisecond,
# so it is opened and closed again every time, and that is fine.
#
# PostgreSQL is a server. Every connection means a TCP handshake, a sign-in and,
# on the server's side, a new process - single milliseconds on localhost, easily
# tens over a network. One Jellyscope page asks for data about twelve times, so
# this price would be paid twelve times for every load.
#
# A pool keeps a handful of connections open and lends them. The price of
# connecting is paid once at start, not with every query.
#
# What it costs: every idle connection holds a process on the server (in the
# order of single MB of memory). Hence min_size = 1 - at rest just one hangs
# there, the rest is connected only when really needed, and disappears again
# after a while of idleness.

_pool: Any = None
_pool_key: tuple | None = None

# The ceiling is the administrator's (Settings -> Database, `DatabaseConfig.pool_max`, 8 by default): the collector
# in the background + a few concurrent requests from the web. Higher rarely helps - the requests are served by a
# limited number of threads anyway - and holds processes on the database server for nothing.

# TCP keepalive on every connection to PostgreSQL (6. 12. 2026): one that died on the way (a firewall, NAT, a router
# restarted) is known in about a minute - 30 s idle, then 3 probes 10 s apart. Without it a query waits for the
# system's timeout, on Linux up to two hours.
KEEPALIVE = {"keepalives": 1, "keepalives_idle": 30, "keepalives_interval": 10, "keepalives_count": 3}


def _connection_arguments(config: dialect.DatabaseConfig) -> dict[str, Any]:
    """How every connection to PostgreSQL is made, a direct one and one of the pool."""
    from psycopg.rows import dict_row

    return {"host": config.host, "port": config.port, "dbname": config.database, "user": config.user,
            "password": config.password, "row_factory": dict_row, "connect_timeout": 10, **KEEPALIVE}


def _pool_identity(config: dialect.DatabaseConfig) -> tuple:
    """What tells us the pool belongs to another server than now - or should be of another size or time zone."""
    return (config.host, config.port, config.database, config.user, config.password, config.pool_max,
            os.environ.get("TZ", "").strip())


# Guards the swap of the shared pool (6. 12. 2026): a change of the pool in Settings holds at once, so requests, the
# collector and the scheduler may all see a new identity together - without the lock each built a pool and closed
# the others', and a request got PoolClosed.
_pool_lock = threading.Lock()


def close_pool() -> None:
    """Closes the pool. Called when the application shuts down and before a restart.

    Without this, after `os.execv` connections would stay hanging that the new
    process knows nothing about, and PostgreSQL would hold them until its own
    timeout.
    """
    global _pool, _pool_key
    with _pool_lock:
        old, _pool, _pool_key = _pool, None, None
    _close_quietly(old)


def _close_quietly(pool: Any) -> None:
    """Closes a pool that is no longer the shared one. Its lent connections close when they come back."""
    if pool is None:
        return
    try:
        pool.close()
    except Exception:  # noqa: BLE001 - an error does not matter while shutting down
        pass


def _is_running(config: dialect.DatabaseConfig) -> bool:
    """Is it the configuration the app runs with? Only that one may build, swap or close the shared pool."""
    return config.to_dict() == database_config().to_dict()


def _get_pool(config: dialect.DatabaseConfig) -> Any:
    """Returns the pool for the given connection, or None.

    None means "go the old way, connection by connection". It happens when:

      * the database is SQLite, or the user switched the pool off in Settings,
      * the psycopg_pool library is not available and cannot be installed,
      * the configuration is not the running one (a page drawn before a change was saved, the target of copying
        the data): it connects directly and never touches the shared pool - it would close the pool others use.

    In all cases the application keeps working, only it connects anew for
    every query. On the same network the difference is small, over a WAN
    noticeable - but it has to work always.
    """
    global _pool, _pool_key

    if not config.is_postgres or not config.use_pool:
        if _is_running(config):
            close_pool()
        return None

    identity = _pool_identity(config)
    with _pool_lock:
        # Under the lock: a check before it could pass a configuration that a reload made stale meanwhile, which
        # would then swap the new pool back for an old one.
        if not _is_running(config):
            return None
        if _pool is not None and _pool_key == identity and not _pool.closed:
            return _pool
        try:
            from psycopg_pool import ConnectionPool
        except ImportError:
            return None
        old = _pool
        _pool = ConnectionPool(
            conninfo="",
            kwargs=_connection_arguments(config),
            min_size=1,
            max_size=config.pool_max,
            # When every connection is lent out, wait at most 10 s, then fail.
            # Without a limit the request would get stuck forever.
            timeout=10.0,
            max_idle=300.0,
            open=True,
            name="jellyscope",
            # Every new connection counts in the application's zone like a direct one (A3-02); a connection that lay
            # idle is checked before it is lent, so a restarted server's dead ones are replaced, not turned into 500s
            # (A3-11, audit 14 Dec 2026) - _check_if_idle.
            configure=_set_up,
            check=_check_if_idle,
            reset=_note_returned,
        )
        _pool_key = identity
        pool = _pool
    _close_quietly(old if old is not pool else None)
    return pool


# A connection is checked before it is lent (A3-11) - only one that lay idle a while. Every check is a round trip and a
# page takes many connections: with the database across a network that was tens of milliseconds a page (the final
# review of 14 Dec 2026). One returned moments ago worked then; a server restarted in between costs that one request.
CHECK_AFTER_IDLE_SECONDS = 5.0
_returned_at: "weakref.WeakKeyDictionary[Any, float]" = weakref.WeakKeyDictionary()


def _note_returned(raw_conn: Any) -> None:
    """The pool's reset: when a connection came back."""
    _returned_at[raw_conn] = time.monotonic()


def _check_if_idle(raw_conn: Any) -> None:
    """The pool's check: a connection idle for CHECK_AFTER_IDLE_SECONDS or more (or never returned) is asked."""
    returned = _returned_at.get(raw_conn)
    if returned is None or time.monotonic() - returned >= CHECK_AFTER_IDLE_SECONDS:
        _live_check(raw_conn)


def _live_check(raw_conn: Any) -> None:
    """psycopg_pool's own check - a round trip; raises when the connection is dead."""
    from psycopg_pool import ConnectionPool

    ConnectionPool.check_connection(raw_conn)


# By pool (its id): the successful and the failed connections counted at the last check, and whether that check found
# the database unreachable. Read and written by web/busy_pool.py only, in the event loop - no lock needed.
_last_check: dict[int, tuple[int, int, bool]] = {}


def is_pool_timeout(error: BaseException) -> bool:
    """Is it psycopg_pool's PoolTimeout (every connection taken, or the database unreachable)? False without the
    library - then there is no pool to time out."""
    try:
        from psycopg_pool import PoolTimeout
    except ImportError:
        return False
    return isinstance(error, PoolTimeout)


def pool_is_full() -> bool | None:
    """Was the shared pool full - every connection open and lent out, the database answering? None = no pool.

    psycopg_pool raises the same PoolTimeout when the database cannot be reached. A healthy pool with clients waiting
    grows to its ceiling, so fewer connections open than the ceiling = it cannot open them: unreachable (False). At
    the ceiling (which counts the attempts under way too): unreachable when it never connected, or when no connection
    succeeded since the last check and either it failed again or that check found it unreachable - the pool retries
    with a backoff of up to minutes, so new failures alone come rarely. Errors of a past outage the pool recovered
    from (its successes grew since) do not count.
    """
    pool = _pool
    if pool is None or pool.closed:
        return None
    counts = pool.get_stats()
    failed = int(counts.get("connections_errors", 0))
    succeeded = int(counts.get("connections_num", 0)) - failed
    seen_succeeded, seen_failed, was_unreachable = _last_check.get(id(pool), (0, 0, False))
    no_success_since = succeeded <= seen_succeeded
    # `pool_size` counts the attempts under way too, so a fresh pool against a dead server sits at its ceiling.
    unreachable = (int(counts.get("pool_size", 0)) < pool.max_size or succeeded == 0
                   or (no_success_since and (was_unreachable or failed > seen_failed)))
    _last_check.clear()                                 # only the shared pool's entry is kept
    _last_check[id(pool)] = (succeeded, failed, unreachable)
    return not unreachable and int(counts.get("pool_available", 0)) == 0


def _borrow(stack: ExitStack, pool: Any) -> Any:
    """A connection from the pool, or None = connect directly. A pool swapped meanwhile (closed under the request)
    is asked once more as the new one - nothing ran on it yet, so trying again is safe; a pool switched off meanwhile
    leaves no new one, and the request connects directly (it used to end in PoolClosed, a 500)."""
    from psycopg_pool import PoolClosed

    try:
        return stack.enter_context(pool.connection())
    except PoolClosed:
        fresh = _get_pool(database_config())
        if fresh is None:
            return None
        if fresh is pool:
            raise
        return stack.enter_context(fresh.connection())


class DatabaseUnavailable(TranslatableError):
    """The database cannot be opened - and we know why.

    A type of its own, so it can be caught in the launcher and printed without
    a stack trace: to somebody whose container did not start, twenty lines
    from the guts of sqlite3 are of no use.

    It is made of several sentences, each a key and its values (`lines`).
    `str(error)` is English (the console), `translated(language)` any language -
    the outage page shows the one the browser asks for. The interface language
    cannot be used: it is a setting stored in the database that could not be opened.
    """

    def __init__(self, lines: list[tuple[str, dict[str, Any]]], retry: bool = False) -> None:
        self.lines = lines
        # Worth trying again by itself: a server that cannot be reached may come up a moment later (a host's reboot) -
        # the outage page then replaces the process once it answers (outage.app). Not a file to fix or a failed
        # conversion: tried again every half a minute, those would restart in a circle.
        self.retry = retry
        super().__init__(lines[0][0], **lines[0][1])

    def translated(self, language: str | None = None) -> str:
        return "\n".join(translate_with(template, language, **values) for template, values in self.lines)

    def __str__(self) -> str:
        return self.translated(SOURCE_LANGUAGE)


class ConversionFailed(DatabaseUnavailable):
    """The database could not be converted to the English names (jellyscope.conversion) - nothing changed.

    A kind of `DatabaseUnavailable`, so the launcher shows the outage page with the reason and what to do.
    """


# What runs a container's application and how it is fixed: on the host, only the data folder.
CONTAINER_ADVICE = ("In a container this is nearly always the owner of the mounted folder: inside runs a user "
                    "with UID 10001, while on the host the folder belongs to somebody else - typically root, "
                    "when Docker created it itself. Fix it on the host, in the folder next to "
                    "docker-compose.yml - and only the data folder, not the whole project:")


def _why_unopenable(path: Path, error: Exception) -> list[tuple[str, dict[str, Any]]]:
    """Why the database file cannot be opened - and what to do about it: sentences as keys and values.

    It is written here because only this moment knows the answer: the path,
    the permissions of the folder and whether we run in a container. A bit
    further on, all that is left of it is "unable to open database file".
    """
    folder = path.parent
    if not folder.is_dir():
        lines = [("The database {path} cannot be opened: the folder {folder} does not exist and cannot be created.",
                  {"path": path, "folder": folder})]
    elif not os.access(folder, os.W_OK | os.X_OK):
        lines = [("The database {path} cannot be opened: the folder {folder} cannot be written to.",
                  {"path": path, "folder": folder})]
    elif path.exists() and not os.access(path, os.W_OK):
        lines = [("The database {path} cannot be opened: the file is read-only.", {"path": path})]
    else:
        lines = [("The database {path} cannot be opened: {error}.", {"path": path, "error": error})]

    # Who we are - without it the folder's owner cannot be compared with anything.
    if hasattr(os, "getuid"):
        lines.append(("The application runs as UID {uid}:{gid}.", {"uid": os.getuid(), "gid": os.getgid()}))

    # The same question as elsewhere in the application, not an own copy of the
    # condition: it recognises Podman too, and a test can substitute it.
    if app_config._in_container():
        lines += [(CONTAINER_ADVICE, {}), ("    sudo chown -R 10001:10001 data", {}), ("    docker compose restart", {})]
    else:
        lines.append(("Check that the folder exists and that the user the application runs as is allowed to "
                      "write into it.", {}))
    return lines


# What to do with a damaged database file (_unopenable, conversion.backup_before).
DAMAGED_ADVICE = ("Put a backup in its place: stop the application, move the file away together with the ones beside it "
                  "that end with -wal and -shm, copy a backup under its name and start again. The backups are in the "
                  "folder set in Settings → Tasks and backups, or in data/backups.")


def is_damaged(error: Exception) -> bool:
    """Does SQLite say the file is damaged, or no database at all?"""
    return (getattr(error, "sqlite_errorcode", None) or 0) & 0xFF in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB)


def _unopenable(path: Path, error: Exception) -> "DatabaseUnavailable":
    """The outage of a SQLite file. Two errors have nothing to do with who owns it: a damaged file, and another process
    writing into it (the previous one still finishing, a tool) - that one is over in a moment, worth trying again."""
    if is_damaged(error):
        return DatabaseUnavailable([("The database file {path} is damaged: {error}.", {"path": path, "error": error}),
                                    (DAMAGED_ADVICE, {})])
    if (getattr(error, "sqlite_errorcode", None) or 0) & 0xFF in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
        return DatabaseUnavailable([("The database {path} cannot be opened: {error}.", {"path": path, "error": error})], retry=True)
    return DatabaseUnavailable(_why_unopenable(path, error))


# The one place the PostgreSQL driver's version is set; the advice for a missing driver installs from it.
DRIVER_REQUIREMENTS = Path(__file__).resolve().parent.parent / "requirements-postgres.txt"


def _numbers_like_sqlite(raw_conn: Any) -> None:
    """A sum comes as SQLite gives it: a whole one an int, any other a float. The driver makes a Decimal of PostgreSQL's
    `numeric` (SUM over a BIGINT is one): it cannot be multiplied by a float, and a webhook wrote the hours as text."""
    from psycopg.adapt import Loader

    class Number(Loader):
        def load(self, data: Any) -> int | float:
            text = bytes(data)
            return int(text) if text.lstrip(b"-").isdigit() else float(text)

    raw_conn.adapters.register_loader("numeric", Number)


def _set_up(raw_conn: Any) -> None:
    """What every PostgreSQL connection needs, a direct one and one of the pool (configure)."""
    _numbers_like_sqlite(raw_conn)
    _set_zone(raw_conn)


def _set_zone(raw_conn: Any) -> None:
    """Sets the connection's time zone to the application's (TZ). Leaves the connection idle (committed): the pool
    calls it for every new connection (configure) - pooled ones used to count days in the server's zone (A3-02)."""
    # The connection's time zone has to be the one the application counts in.
    #
    # Without it, "local time" is counted in TWO places differently:
    #   * in SQL (date(x, 'localtime')) by the zone of the database server,
    #   * when printing times in Python by the zone of the application's server.
    #
    # When they differ - and they often do, PostgreSQL usually runs in UTC -
    # a day in a chart does not end where the listing ends it. A click on
    # the day then shows records too that belong elsewhere by the time shown.
    #
    # TZ is set by the service configurations in deploy/ (Europe/Prague).
    zone = os.environ.get("TZ", "").strip()
    if zone:
        try:
            with raw_conn.cursor() as cursor:
                # The zone name cannot be passed as a parameter, so it is
                # checked before it is inserted - only what looks like a
                # zone name may go into SQL.
                if re.fullmatch(r"[A-Za-z0-9_+\-/]{1,64}", zone):
                    cursor.execute(f"SET TIME ZONE '{zone}'")
            raw_conn.commit()
        except Exception:  # noqa: BLE001 - a wrong zone must not bring the start down
            log.warning("time zone %r could not be set", zone)
            # A zone the server does not know fails the transaction: without the rollback the pool threw every new
            # connection away, and a direct one failed every query after (the final review of 14 Dec 2026).
            try:
                raw_conn.rollback()
            except Exception:  # noqa: BLE001 - a broken connection is the pool's to replace
                pass


def _unreachable(config: dialect.DatabaseConfig, error: Exception) -> "DatabaseUnavailable":
    """The outage sentence for a PostgreSQL server that cannot be reached - where it tried, the driver's reason. Worth
    trying again: the server may come up a moment later."""
    return DatabaseUnavailable([(
        "PostgreSQL at {address} cannot be reached: {error}",
        {"address": f"{config.user}@{config.host}:{config.port}/{config.database}", "error": str(error).strip()})], retry=True)


def _open_raw(config: dialect.DatabaseConfig) -> Any:
    if config.is_postgres:
        try:
            import psycopg
        except ImportError as exc:  # pragma: no cover - depends on the installation
            # Three things this message used to break on:
            #
            # 1. It advised `psycopg[binary,pool]`, so it looked as if it
            #    enforced the connection pool - even when the user had it
            #    switched off. The pool is an extra; without psycopg you do
            #    not connect to PostgreSQL at all, pool on or not.
            #
            # 2. It advised a bare `pip`, but the application runs in a
            #    virtual environment. Installing into the system python
            #    would be pointless (and newer Ubuntu would refuse it
            #    outright). sys.executable is the right python - the one
            #    this is running with right now.
            #
            # 3. A bare "psycopg[...]" installed the newest driver, not the version requirements-postgres.txt
            #    pins - and in our image a driver installed by hand is gone with the next rebuild of the image.
            #
            # An unavailable database like the others: at the start the launcher answers it with the stand-in
            # page. As a bare error it ended the start, and a container restarted it round and round.
            if load_config().our_image:
                raise DatabaseUnavailable([(
                    "PostgreSQL needs the psycopg library, and in the Jellyscope Docker image it is part of the "
                    "image: one installed by hand in the container is gone with the next rebuild. Set PSYCOPG=1 in "
                    ".env (or leave PSYCOPG out, 1 is the default) and rebuild the image:\n"
                    "    docker compose up -d --build", {})]) from exc
            raise DatabaseUnavailable([(
                "PostgreSQL needs the psycopg library. Install it into the same environment the application runs "
                "in, at the version the application pins:\n    {python} -m pip install -r {requirements}\n"
                "Then restart the application.",
                {"python": sys.executable, "requirements": str(DRIVER_REQUIREMENTS)})]) from exc

        try:
            raw_conn = psycopg.connect(**_connection_arguments(config))
        except psycopg.OperationalError as error:
            # At the start the launcher answers this with the outage page; a bare driver error used to end it with
            # a traceback (audit 14 Dec 2026, A9-04). The driver's message names no password.
            raise _unreachable(config, error) from error

        _set_up(raw_conn)
        return raw_conn

    path = BASE_DIR / config.path           # an absolute one stays as it is
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(path, timeout=15.0)
        # row_factory makes the results come out as dicts (row["name"])
        # instead of anonymous tuples (row[3]). The code is readable then.
        connection.row_factory = sqlite3.Row
        # SQLite knows the case of ASCII letters only (see contains()) and sorts by their numbers.
        connection.create_function("lower_all", 1, lambda text: str(text).lower() if text is not None else None, deterministic=True)
        connection.create_function("alphabetical", 1, folded, deterministic=True)
        # What is deleted is overwritten at once, not only no longer found (compact). Debian's SQLite does it by itself.
        connection.execute("PRAGMA secure_delete = ON")
        # WAL = Write-Ahead Logging. It lets one process write while another
        # reads at the same time. Exactly our case: the collector writes in the
        # background, the web reads.
        #
        # Inside the `try` on purpose: SQLite can open a file read-only, so
        # the connection comes into being and only this PRAGMA fails on
        # "attempt to write a readonly database". From outside it is the same
        # failure as "unable to open database file", and the same answer
        # belongs to it.
        connection.execute("PRAGMA journal_mode = WAL")
        connection.execute("PRAGMA foreign_keys = ON")
    except (OSError, sqlite3.Error) as error:
        # SQLite has a single sentence for this: "unable to open database file"
        # or "attempt to write a readonly database". There is no path in it,
        # no reason, nothing about what to do - and in a container it is the
        # most common error at the first start of all.
        raise _unopenable(path, error) from error
    return connection


@contextmanager
def connect(config: dialect.DatabaseConfig | None = None) -> Iterator[Connection]:
    """Opens a connection to the database as a "context manager" (used with `with`).

        with db.connect() as conn:
            conn.execute("INSERT ...")
        # here the change is saved and the connection closed

    When an error happens inside the block, the changes are rolled back - so
    the database never stays in the middle of a half-done operation.
    """
    config = config or database_config()

    # On PostgreSQL we borrow the connection from the pool and give it back at
    # the end - we do not close it. `pool.connection()` itself rolls back when
    # the block ends with an exception, and tidies the connection up before
    # lending it to the next one.
    pool = _get_pool(config) if config.is_postgres else None
    if pool is not None:
        with ExitStack() as stack:
            raw = _borrow(stack, pool)
            if raw is not None:
                connection = Connection(raw, config.kind)
                yield connection
                connection.commit()
                return

    connection = Connection(_open_raw(config), config.kind)
    try:
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


# The part of an SQLite file that has to be empty before it is rewritten (compact): one N-th of its pages.
REWRITE_FROM = 5


def compact() -> bool:
    """Leaves no trace of deleted rows in the database's files - and gives the room back, when there is much of it.

    Without this, "deleted" is just an entry in a list: the row is no longer
    found, but its bytes stay in the file until something overwrites them.
    Whoever has access to the file can read them.

    SQLite overwrites what it deletes by itself (secure_delete, _open_raw); the journal next to it holds the old pages
    and goes here (wal_checkpoint). The whole file is rewritten (VACUUM) only when a good part of it is empty: that
    takes a lock on everything, twice the size of the file and as many writes - with the clean-up on it used to be every
    night, for the rows of one day. New rows use the empty room.

    PostgreSQL can do it with `VACUUM FULL`, but that locks the table for the time - so just the plays and their bin,
    not the whole database.

    Returns whether it worked. When not, the data are deleted anyway; only
    something of them is left in the file, and that shows in the log.
    """
    config = database_config()
    try:
        if config.is_postgres:
            with connect(config) as conn:
                # VACUUM must not run in a transaction, and psycopg opens one
                # by itself. Hence autocommit - and back at the end, so the
                # next loan from the pool does not get a changed connection.
                raw = conn._raw
                previous = raw.autocommit
                raw.rollback()
                raw.autocommit = True
                try:
                    with raw.cursor() as cursor:
                        # The bin too: a forgotten viewer's rows went through it (purge.empty_bin).
                        cursor.execute(f"VACUUM (FULL, ANALYZE) playback, {PLAYBACK_BIN}")
                finally:
                    raw.autocommit = previous
        else:
            raw_conn = _open_raw(config)
            try:
                # `isolation_level = None` means "no transaction".
                raw_conn.isolation_level = None
                empty, pages = (raw_conn.execute(f"PRAGMA {name}").fetchone()[name] for name in ("freelist_count", "page_count"))
                if empty * REWRITE_FROM > pages:
                    raw_conn.execute("VACUUM")
                # A reader kept the journal (it waited for it as for any lock).
                if raw_conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()["busy"]:
                    raise sqlite3.OperationalError("another connection is reading")
            finally:
                raw_conn.close()
    except Exception as error:      # noqa: BLE001 - tidying up must not bring the action down
        log.warning("the database could not be rewritten: %s", error)
        return False
    log.info("database rewritten, no trace left of the deleted rows")
    return True


def _importable(name: str) -> bool:
    """Is the library installed?

    We ask by trying to import it, not by looking for a file: a broken
    installation (a missing system library psycopg builds on) is on the disk
    but cannot be imported - and for us that is the same as if it were not
    there.
    """
    try:
        importlib.import_module(name)
    except ImportError:
        return False
    return True


def psycopg_available() -> bool:
    """Is the PostgreSQL driver available?

    Used by Settings: when the driver is there (as it usually is after an
    installation by the script), it makes no sense to show the user how to
    install it. Advice you do not need only takes up space and confuses.
    """
    return _importable("psycopg")


def pool_stats() -> dict[str, Any] | None:
    """The pool's state for Settings -> Database. None = not PostgreSQL; {"pool": False} = connection by connection;
    otherwise {"pool": True, "used", "open", "max"} (psycopg_pool's own counts, read without a connection)."""
    config = database_config()
    if not config.is_postgres:
        return None
    pool = _get_pool(config)
    if pool is None:
        return {"pool": False}
    counts = pool.get_stats()
    size, available = int(counts.get("pool_size", 0)), int(counts.get("pool_available", 0))
    return {"pool": True, "used": max(0, size - available), "open": size, "max": int(counts.get("pool_max", config.pool_max))}


def pool_available() -> bool:
    """Is the library for the connection pool available?"""
    return _importable("psycopg_pool")


def test_connection(config: dialect.DatabaseConfig) -> tuple[bool, str]:
    """Tries to connect. Returns (success, a message for the user).

    The connection is made **directly** here, outside the pool. We test
    whether the server can be reached, not the pool - and were the test to
    borrow a connection, it would create a pool for a server the application
    has not been switched to yet.
    """
    raw = None
    try:
        raw = _open_raw(config)
        Connection(raw, config.kind).execute("SELECT 1 AS ok").fetchone()
    except Exception as exc:  # noqa: BLE001 - the message is shown to the user
        return False, f"{type(exc).__name__}: {error_text(exc)}"
    finally:
        if raw is not None:
            try:
                raw.close()
            except Exception:  # noqa: BLE001
                pass

    # A pool switched on without the library is not an error, but the user
    # should know - otherwise they would wait for a speed-up that never comes.
    if config.is_postgres and config.use_pool and not pool_available():
        return True, translate_with(
            "The connection works: {database} - but the connection pool cannot be switched on, the library "
            "psycopg_pool is missing. The application will go on, it will only open connections one by one.",
            None, database=config.describe())
    return True, translate_with("The connection works: {database}", None, database=config.describe())


# ---------------------------------------------------------------------------
# Creating and maintaining the schema
# ---------------------------------------------------------------------------

# Columns added to the project only later.
#
# Why it is needed: `CREATE TABLE IF NOT EXISTS` does not add a new column to
# a table that already exists - the statement is simply skipped. Whoever ran
# the application before would have the old table after an update, and the
# application would report "no such column". So at every start we check that
# all the expected columns exist, and add the missing ones.
#
# This is called a **database migration**. Big projects have whole libraries
# for it; this dictionary is enough for us.
MIGRATIONS: dict[str, dict[str, str]] = {
    "sonarr_event": {
        # The file an import is of (23. 12. 2026): Sonarr writes one record per episode, so a file with two was counted
        # twice. The next sync reads the whole history once more to fill it in (`version` in arr/sonarr/sync.py).
        "file_id": "INTEGER",
    },
    "sonarr_title": {
        # For the links from a title to its page in Sonarr (app_links.py): the series in that address and its copies in
        # Jellyfin. The next sync fetches the list of series again and fills them in (LIST_VERSION in arr/sonarr/titles.py).
        "slug": "TEXT NOT NULL DEFAULT ''",
        "jellyfin_ids": "TEXT NOT NULL DEFAULT ''",
    },
    "scan_log": {
        # A task's message as an English key with its values apart (21. 11. 2026), so each reader gets
        # it in their language - i18n.message_parts / stored_text. Empty in older rows.
        "message_values": "TEXT",
    },
    "libraries": {
        # Every Jellyfin library is stored since 16. 11. 2026 (the Library page takes them all
        # over); a library missing from two sync runs in a row is hidden (stats.library_cards).
        "missing_runs": "INTEGER NOT NULL DEFAULT 0",
    },
    "library_snapshot": {
        # Parts by content kind, JSON {"music": {"items", "size"}} (16. 11. 2026); `size_bytes` is the
        # whole from then on. NULL = written before, video only - completed when read.
        "kinds": "TEXT",
    },
    "items": {
        # The values of an analysis error's key (21. 11. 2026, i18n.message_parts) - the item's page reads
        # it in the reader's language.
        "tech_error_values": "TEXT",
        # Copies of the same movie in one library: on a secondary copy the id
        # of the main one, otherwise empty. Recounted by scanner.recount_copies().
        "main_id": "TEXT",
        # When a sync stored the title for the first time (22. 12. 2026): a title that came to a library after the same
        # one was last seen in another was moved there, a title both had is not merged by itself (same_title.py).
        # NULL = it was here before the column.
        "first_seen_at": "TEXT",
        # A fingerprint of the image from Jellyfin (ImageTags.Primary). Another
        # image = another fingerprint, so it tells us the cached one is no
        # longer valid. See web.library.item_image() and scanner.writing._forget_images().
        "image_tag": "TEXT",
        # A fingerprint of the SERIES poster (Jellyfin reports it with every
        # episode as SeriesPrimaryImageTag). We have no item for the series, so
        # without it there was nothing to compare its poster with - and an
        # image once downloaded stayed there forever.
        "series_image_tag": "TEXT",
        "audio_languages": "TEXT",
        "subtitle_languages": "TEXT",
        "default_audio_language": "TEXT",
        # What the file name promises but cannot be assigned to a particular
        # stream. Added to the language summaries - see scanner.stream_languages._recount_item_languages.
        "audio_from_name": "TEXT",
        "subtitle_from_name": "TEXT",
        # The title's id in TMDB, for an episode its series' one. It survives re-encoding the
        # file, unlike Jellyfin's ItemId - see same_title.py.
        "tmdb_id": "TEXT",
        # Genres from Jellyfin, separated by a vertical bar. Used in the user's
        # detail - "what does this person actually watch".
        "genres": "TEXT",
        # The dynamic range as Jellyfin reports it (SDR/HDR/DOVI).
        # Next to what ffprobe measured: Dolby Vision in Matroska can be read
        # only by ffmpeg 5, so an older ffprobe reports just "HDR" and the DV
        # gets lost. Jellyfin knows it, though. See stats.tech.RANGE_CASE.
        "video_range_reported": "TEXT",
    },
    "dashboard_layout": {
        # The width of a card in the custom dashboard. Empty = as the card
        # has it in the registry; a person can switch it while editing the dashboard.
        "width": "TEXT",
    },
    "item_streams": {
        # Where the stream's language comes from. Empty = from the source of
        # technical data, "jellyfin" = the file did not state it and it was
        # filled in from the library.
        "language_source": "TEXT",
    },
    "accounts": {
        # Which Jellyfin viewer the account belongs to. Empty = a local
        # account that has nothing to do with Jellyfin. This id tells which
        # playbacks are "mine" - it is the same id as in the table `users`.
        "jellyfin_user_id": "TEXT",
        # The account's own permissions as JSON, or NULL = the group's settings
        # apply (readers / viewers). See access.own_permissions().
        "permissions": "TEXT",
        # The interface language the account chose on the My account page.
        # NULL = the server's language. See i18n.current_language().
        "ui_language": "TEXT",
        # May the account make its own API key? "1" / "0", NULL = by the
        # group. See access.may_have_key().
        "may_have_key": "TEXT",
        # May the seasonal decoration move? "0" = the account switched the
        # animations off on the My account page, NULL = they move. See seasonal.motion().
        "events_motion": "TEXT",
        # The year whose Year in review the account was offered in the window after signing in (or opened by
        # itself), "2026"; NULL = not yet - the window comes once a year. See web.base.year_greeting().
        "year_greeted": "TEXT",
        # "1" = the limit of a sign-in's length does not hold for the account (Settings → Accounts, Do not sign out), only
        # 14 days without a visit do. NULL = it holds. See web_sessions.limit_days().
        "keep_signed_in": "TEXT",
    },
    "users": {
        # A fingerprint of the profile picture from Jellyfin (PrimaryImageTag
        # from /Users). NULL = no picture. The fingerprint also tells when it
        # changes - it is in the address the browser remembers. See web.my_account.my_image().
        "image_tag": "TEXT",
        # The number of "Viewer N" with hidden names, given once (access.number_new_viewers, audit 14 Dec 2026,
        # A1-06): the order of the random ids moved every viewer after a new one.
        "nickname_order": "INTEGER",
    },
    "api_tokens": {
        # Whom the key belongs to. NULL = a root key (without an owner, keys
        # from the time before owners included). A deleted account takes its
        # keys with it. See api.verify_token().
        "account_id": "INTEGER REFERENCES accounts(id) ON DELETE CASCADE",
        # Permissions of a root key: NULL = everything (keys from before owners too - so
        # Grafana does not break after an update), otherwise JSON from api.pack_key_permissions.
        "permissions": "TEXT",
        # active / disabled. Only an admin may switch it off and on;
        # revoking is deleting the row.
        "status": "TEXT NOT NULL DEFAULT 'active'",
    },
    "playback": {
        "audio_language": "TEXT",
        "subtitle_language": "TEXT",
        # Running, or paused? Added at run time to older databases too - see
        # the migration below.
        "is_paused": "INTEGER NOT NULL DEFAULT 0",
        # Dimensions of the picture the session is playing right now. They used
        # to be taken from the table `items`, so for an episode we had not
        # synchronised yet the resolution was missing altogether. The session
        # knows it itself.
        "video_width": "INTEGER",
        "video_height": "INTEGER",
        # The length of the programme as the session itself reports it. It used
        # to be taken from the table `items` only, so for an episode we had not
        # synchronised yet the progress could not be counted - and the
        # indicator was missing.
        # BIGINT, not INTEGER: one tick is 100 nanoseconds, so a quarter-hour
        # episode has over 9 billion - that does not fit into a 4-byte INTEGER
        # in PostgreSQL ("integer out of range").
        "media_runtime_ticks": "BIGINT",
        # The language playing RIGHT NOW. Next to it stands `audio_language`,
        # which keeps the first one found. Each answers a different question -
        # see collector._store_sessions().
        "current_audio_language": "TEXT",
        "current_subtitle_language": "TEXT",
        # Since when the current combination of streams plays and whether it has
        # been counted in the statistics yet. See collector.MIN_LANGUAGE_SECONDS.
        "language_since": "TEXT",
        "language_confirmed": "INTEGER NOT NULL DEFAULT 0",
        # What exactly happens in a transcode - see collector._describe_stream().
        # A bare "transcode" does not say whether the server re-encodes the
        # picture (expensive), only the sound (cheap), or burns in subtitles.
        "transcode_video_direct": "INTEGER",
        "transcode_audio_direct": "INTEGER",
        "transcode_hw": "TEXT",
        # How fast the conversion runs - now, and the average through the sum
        # and the number of samples (whole numbers: decimals make no difference
        # to the question "does it keep up?"). `video_fps` is the frame rate of
        # the video itself, which the speed of the conversion is compared with.
        # See collector._describe_stream().
        "transcode_fps": "INTEGER",
        "transcode_fps_sum": "INTEGER NOT NULL DEFAULT 0",
        "transcode_fps_samples": "INTEGER NOT NULL DEFAULT 0",
        "video_fps": "INTEGER",
        # The keys of the records other sources have of the same viewing, one on a line (importers/matching.py).
        "merged_keys": "TEXT",
    },
}


# Columns whose original type turned out not to be enough.
#
# The migrations above can only **add** a column. When it turns out later
# that it should have had another type, that does not help the tables that
# already exist - and the error shows only at run time ("integer out of range").
#
# It concerns PostgreSQL only: INTEGER is four bytes there. SQLite sizes it by
# the value, so there is nothing to overflow.
TYPE_FIXES: dict[tuple[str, str], str] = {
    # One tick is 100 nanoseconds, so a quarter-hour episode has over
    # 9 billion - it does not fit into a four-byte INTEGER.
    ("playback", "media_runtime_ticks"): "BIGINT",
}


def _migrate(conn: Connection) -> list[str]:
    """Adds the columns the database does not have yet. Returns what it added."""
    added: list[str] = []
    for table, columns in MIGRATIONS.items():
        existing = conn.table_columns(table)
        if not existing:
            continue  # the table does not exist yet, the schema creates it
        if table == "items" and "first_seen_at" not in existing and "tmdb_id" in existing:
            # Until 1.10.2 an episode kept a TMDB id of its own (libraries with NFO files have them), now its series' one
            # (scanner.sync.tmdb_id_of). The next library sync gives it to the episodes that are there, nobody to those in
            # the archive: with their own they would be episodes of another series for good, and one that comes back would
            # not find its history. Before the column, so that a start stopped between the two does it again.
            conn.execute("UPDATE items SET tmdb_id = NULL WHERE type = 'Episode' AND tmdb_id IS NOT NULL")
        for column, column_type in columns.items():
            if column not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {column_type}")
                added.append(f"{table}.{column}")

    if conn.is_postgres:
        for (table, column), new_type in TYPE_FIXES.items():
            # Only when it is another one: even an ALTER with nothing to do locks the whole table at every start.
            if conn.table_columns(table).get(column, new_type).upper() != new_type:
                conn.execute(f"ALTER TABLE {table} ALTER COLUMN {column} TYPE {new_type}")
    return added


def _is_index(statement: str) -> bool:
    """Does this statement create an index? Leading comments are skipped."""
    for line in statement.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("--"):
            continue
        return stripped.upper().startswith(("CREATE INDEX", "CREATE UNIQUE INDEX"))
    return False


def _split_indexes(script: str) -> tuple[str, str]:
    """Splits the schema into two parts: tables and indexes.

    Why: an index refers to a column, and `CREATE TABLE IF NOT EXISTS` does
    not add a new column to a table that already exists. Whoever ran the
    application before would therefore have an old table without `tmdb_id`,
    but the schema would try to create `idx_items_tmdb` right away - and the
    whole start would fail on "no such column: tmdb_id".

    So the right order is: **tables, then migrations, only then indexes.**
    The split goes by lines - a statement ends with a line ending in a
    semicolon. That is enough for us here; more complex SQL (say triggers
    with a nested `BEGIN ... END;`) the schema does not have.
    """
    tables: list[str] = []
    indexes: list[str] = []
    statement: list[str] = []

    for line in script.splitlines(keepends=True):
        statement.append(line)
        if line.rstrip().endswith(";"):
            text = "".join(statement)
            (indexes if _is_index(text) else tables).append(text)
            statement = []

    if statement:
        # The rest without a semicolon - typically a comment at the end of the file.
        tables.append("".join(statement))

    return "".join(tables), "".join(indexes)


def init_db(config: dialect.DatabaseConfig | None = None) -> list[str]:
    """Creates the tables, adds the missing columns and sets the default values.

    When it turns out meanwhile that the database cannot be written to,
    `DatabaseUnavailable` is raised with an understandable explanation - see
    `_open_raw`. It need not show when opening: a read-only file opens fine,
    and only the first write tells it will not work.
    """
    config = config or database_config()
    schema_file = SCHEMA_POSTGRES if config.is_postgres else SCHEMA_SQLITE
    tables, indexes = _split_indexes(schema_file.read_text(encoding="utf-8"))

    with _guarded_writes(config):
        # The old names first: the schema's CREATE TABLE IF NOT EXISTS would make the new ones empty beside them.
        from . import conversion
        conversion.convert(config)
        return _init_db(config, tables, indexes)


@contextmanager
def _guarded_writes(config: dialect.DatabaseConfig) -> Iterator[None]:
    """A write that failed for lack of permissions turned into `DatabaseUnavailable`."""
    try:
        yield
    except sqlite3.Error as error:
        if config.is_postgres:
            raise
        raise _unopenable(BASE_DIR / config.path, error) from error


def _init_db(config: dialect.DatabaseConfig, tables: str,
             indexes: str) -> list[str]:
    with connect(config) as conn:
        conn.executescript(tables)
        added = _migrate(conn)
        _ensure_playback_bin(conn)
        _lock_against_1_8(conn)
        if indexes.strip():
            conn.executescript(indexes)
        for key, value in DEFAULT_SETTINGS.items():
            # ON CONFLICT DO NOTHING is understood by both databases - unlike
            # SQLite's construct INSERT OR IGNORE, which is its own only.
            conn.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?)"
                " ON CONFLICT (key) DO NOTHING",
                (key, value),
            )
        # Checking for a new version moved among the tasks. Whoever had it
        # switched on should keep it on - otherwise it would quietly stop
        # working after an update, with no way of telling why.
        old_check = conn.execute(
            "SELECT value FROM settings WHERE key = 'update_check_enabled'"
        ).fetchone()
        # By the column's name, not by position: PostgreSQL returns a dict and
        # `row[0]` is a KeyError on it. SQLite handles both, so it does not
        # show during development - it shows only at start for people with
        # PostgreSQL, and in such a way that the application does not start at all.
        if old_check is not None and str(dict(old_check).get("value")) == "1":
            conn.execute(
                "INSERT INTO settings (key, value) VALUES ('task_updates_enabled', '1')"
                " ON CONFLICT (key) DO NOTHING")

        for key in DROPPED_SETTINGS:
            conn.execute("DELETE FROM settings WHERE key = ?", (key,))

    forget_settings()   # the schema may have changed

    # The first filling from .env is done only for the database the
    # application really uses.
    #
    # `init_db()` is called on a **foreign** database too - when data are
    # moved elsewhere in Settings, the schema is created there by the same
    # function. But seed_from_env() reads and writes through the default
    # connection, so it would touch a database that is not the point here at
    # all (and when moving into a database not created yet, it would fail
    # outright).
    if config is database_config():
        seed_from_env()
    return added


# Every table of the schema, in the order they can be filled in:
# `item_streams` refers to `items`, `dashboard_layout` and `api_tokens` to
# `accounts`. They are to be deleted in the reverse order.
#
# The single list for the backup by own export (tasks.BACKED_UP_TABLES)
# and for the conversion SQLite <-> PostgreSQL (dbmigrate.TABLES). The
# conversion used to have its own, hand-written list - and with new tables
# it silently left out API keys, dashboards or file versions. Tests guard it
# against both schemas (test_own_export_pg, test_database_conversion): a
# table added to schema.sql has to be added here too.
TABLES = ("libraries", "users", "items", "item_versions", "item_streams",
          "accounts", "dashboard_layout", "library_snapshot", "library_disk_snapshot",
          "settings", "scan_log", "api_tokens", "login_blocks", "web_sessions",
          "forgettings", "playback", "detailed_map_tile", "sonarr_event", "sonarr_title", "radarr_event", "radarr_title",
          "lidarr_event", "lidarr_title", "readarr_event", "readarr_title", "seerr_request", "bazarr_event",
          "prowlarr_hour", "prowlarr_grab", "prowlarr_indexer", "prowlarr_sample",
          "music_artist", "music_album", "music_track", "book", "webhooks")


# The bin of forgotten viewers. On forgetting, rows are **moved** here, so
# they can be brought back until night; at night the bin is emptied for real.
PLAYBACK_BIN = "playback_bin"


def _ensure_playback_bin(conn: Any) -> None:
    """Creates the bin and evens its columns up with `playback`.

    The bin is **not** in schema.sql on purpose: were it written by hand,
    after a column was added to `playback` it would silently lose a part of
    the data - and that would show only when somebody wanted to bring a
    forgotten viewer back, that is exactly when it matters. This way it is
    made from its shape.

    `event_id` in addition: it tells which forgetting a row belongs to, and a
    whole group is brought back at once.
    """
    # The shape is taken from an empty select, not from `CREATE TABLE (LIKE ...)`:
    # both databases do this the same - and above all, the word LIKE does not
    # pass this way, which our dialect translator changes to ILIKE (see
    # dialect.translate) and PostgreSQL then refuses the DDL. One statement with `event_id`
    # in it: SQLite commits each DDL by itself, and a start stopped between two of them (a full
    # disk) left a bin without the column - no later start got past the index below.
    conn.execute(f"CREATE TABLE IF NOT EXISTS {PLAYBACK_BIN} AS"
                 " SELECT playback.*, CAST(NULL AS INTEGER) AS event_id FROM playback WHERE 1=0")
    # Columns added to `playback` only after the bin was created (event_id: a bin of an interrupted first start).
    has = conn.table_columns(PLAYBACK_BIN)
    for column, column_type in {**conn.table_columns("playback"), "event_id": "INTEGER"}.items():
        if column not in has:
            conn.execute(f"ALTER TABLE {PLAYBACK_BIN} ADD COLUMN {column} {column_type}")
            log.info("bin: column %s added", column)

    # On every start, not only with a new bin: the bin is not in schema.sql, and the conversion to
    # English names on SQLite (which cannot rename an index) drops its old index.
    conn.execute(f"CREATE INDEX IF NOT EXISTS idx_playback_bin_event"
                 f" ON {PLAYBACK_BIN} (event_id)")


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------

# Settings are read very often - and that used to mean a new connection to the
# database every time. It showed worst in translation: every `_("text")` in a
# template called `get_setting("ui_language")`, so one page opened over a
# hundred connections and spent most of its time doing it.
#
# So the whole table is kept in memory. It is small (a few dozen rows) and
# changes rarely.
#
# One's own write goes into the memory at once, so within the own process a
# change is immediate. The memory is read again after a few seconds, for what
# another process changed (manage.py, a second instance over a shared
# PostgreSQL).
#
# The code on the web's event loop reads settings all the time - the collector,
# the watchers, the headers of a page. It never waits for them: an old snapshot
# answers and a new one is read in a thread. With PostgreSQL gone each of those
# reads held the loop for ten seconds, and with it everybody (the audit of
# 22 Dec 2026). A snapshot that cannot be read again holds until it can: whoever
# needs the database learns of it by a query of their own.
_settings_cache: dict[str, str] | None = None
_settings_cached_at: float = 0.0
SETTINGS_CACHE_SECONDS = 5.0
# How many writes there were and how many are going on: a read of the table that began before a write must not put the
# old values back, and of two writes at once nobody knows which one was the last.
_settings_writes = 0
_settings_being_written = 0
_settings_guard = threading.Lock()
_settings_reading = threading.Lock()        # an old snapshot is read again by one thread at a time


def _read_settings() -> dict[str, str]:
    """Reads the table - into the memory too, unless a setting was written meanwhile."""
    global _settings_cache, _settings_cached_at

    began, writes = time.monotonic(), _settings_writes
    with connect() as conn:
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
    fresh = {row["key"]: row["value"] for row in rows}
    with _settings_guard:
        if writes == _settings_writes:
            _settings_cache, _settings_cached_at = fresh, began
    return fresh


def _read_settings_again() -> None:
    """A new snapshot in place of an old one (called with _settings_reading taken). When the database does not answer,
    the old one holds for another while."""
    global _settings_cached_at
    try:
        _read_settings()
    except Exception:  # noqa: BLE001 - see above: the caller's own query says what is wrong
        _settings_cached_at = time.monotonic()
    finally:
        _settings_reading.release()


def _stored_settings() -> dict[str, str]:
    """What really is in the settings table (without the default values)."""
    snapshot = _settings_cache
    if snapshot is None:
        return _read_settings()
    if time.monotonic() - _settings_cached_at < SETTINGS_CACHE_SECONDS or not _settings_reading.acquire(blocking=False):
        return snapshot
    try:
        asyncio.get_running_loop().run_in_executor(None, _read_settings_again)
    except RuntimeError:            # not on an event loop
        _read_settings_again()
        return _settings_cache or snapshot
    return snapshot


def forget_settings() -> None:
    """Throws the remembered settings away - after a write that did not go through set_settings."""
    global _settings_cache, _settings_writes
    with _settings_guard:
        _settings_writes += 1
        _settings_cache = None


def get_settings_together(*keys: str) -> tuple[str, ...]:
    """Several settings from ONE snapshot of the table, "" for a missing one.

    For values that belong together - an app's address and its key: two get_setting calls could fall on both
    sides of a save, and a card or a poster fetched in a thread then sent the old key to the new address (audit
    14 Dec 2026, A6-01). set_settings writes such values in one transaction.
    """
    stored = _stored_settings()
    return tuple(str(stored.get(key) or "") for key in keys)


def get_setting(key: str, default: str | None = None) -> str:
    stored = _stored_settings()
    if key in stored and stored[key] is not None:
        return stored[key]
    if default is not None:
        return default
    return DEFAULT_SETTINGS.get(key, "")


def get_json(key: str, default: Any) -> Any:
    """A setting stored as JSON. Nothing stored, broken or of another shape than `default` = the default."""
    try:
        value = json.loads(get_setting(key, "") or "null")
    except (ValueError, RecursionError):
        return default
    return value if isinstance(value, type(default)) else default


# Settings that must never get into a page or a template.
#
# The API key for Jellyfin is a password: whoever has it can do anything with
# someone else's server that its owner can. So it does not belong in the
# browser, not even by mistake. The SMTP password, the Discord webhook and the
# Telegram token are access credentials like the Jellyfin key - whoever has
# them can send messages in your name.
SECRET_SETTINGS = ("jellyfin_api_key", "notify_smtp_password",
                   "notify_discord_webhook", "notify_telegram_token",
                   # The keys of the *Arr apps (jellyscope/arr/). Listed: db must not
                   # reach for the apps' packages (a cycle) - a new app adds its
                   # row, guarded by tests/test_arr_registry.py.
                   "arr_sonarr_api_key", "arr_radarr_api_key", "arr_lidarr_api_key", "arr_readarr_api_key", "arr_bazarr_api_key", "arr_prowlarr_api_key",
                   # The Seerr key (jellyscope/seerr/).
                   "seerr_api_key")


def prefill_backup_folder() -> str:
    """In OUR image, sets the backup folder when none is set.

    Without it the backup task ended on "Neni nastavena cesta pro zalohy" -
    and whoever filled the path in easily hit a place outside the mounted
    folder. Such a backup is stored inside the container and disappears with
    the next build; meanwhile the task reports for months that it ran.

    So next to the database there is `backups/`, that is inside /app/data - a
    folder our compose always mounts outside, so the backup can be reached
    from the host too.

    **Only for our image.** It used to be enough to be "in any container",
    and that was guessing: in someone else's container (LXC, a foreign image)
    we know nothing about a mounted volume, so `data/backups` is not a clever
    default but an unrequested change of settings. And on an own machine even
    less: there the sensible place for backups is another disk or the
    network, not a folder next to the database.
    """
    config = load_config()
    if not config.our_image or get_setting("backup_path", "").strip():
        return ""

    path = config.database_path.parent / "backups"
    set_setting("backup_path", str(path))
    log.info("backups will be written to %s", path)
    return str(path)


def get_settings() -> dict[str, str]:
    """All the settings at once - the default values overridden by what is in the DB."""
    values = dict(DEFAULT_SETTINGS)
    for key, value in _stored_settings().items():
        values[key] = value if value is not None else ""
    return values


def get_public_settings() -> dict[str, str]:
    """The settings without secrets - this may be passed to a template.

    Templates print the API key nowhere today, but the whole dictionary used
    to be passed to them, the key included. One `{{ settings.jellyfin_api_key }}`
    would do (say while debugging) and the key would end up in the page
    source. It is cheaper not to let it in here at all than to watch that
    nobody prints it.
    """
    values = get_settings()
    for key in SECRET_SETTINGS:
        values.pop(key, None)
    return values


# What is written into the log by name only. A password, a token or a key
# have no business there - it is enough to know they changed.
SECRET_PARTS = ("heslo", "password", "token", "webhook", "api_key", "secret")

# Operational records, not settings: they rewrite themselves, and nothing but
# noise would be left of them in the log. An underscore at the start marks the
# collector's records - the time of the last query is rewritten with every
# query to Jellyfin.
UNLOGGED_SETTINGS = ("_", "jellyfin_version", "notify_state_", "db_compaction_pending",
                     # The state and the mark of the *Arr sync change with every run (once
                     # an hour) - in the log they would be just noise. Listed per app: db
                     # must not reach for the arr package (a cycle); a new app adds its two rows.
                     "arr_sonarr_state", "arr_sonarr_last_sync", "arr_sonarr_history_version", "arr_radarr_state", "arr_radarr_last_sync",
                     "arr_lidarr_state", "arr_lidarr_last_sync", "arr_lidarr_titles", "arr_lidarr_titles_version",
                     "arr_readarr_state", "arr_readarr_last_sync", "arr_readarr_titles", "arr_readarr_titles_version", "arr_readarr_app_name",
                     "arr_bazarr_state", "arr_bazarr_last_sync",
                     "arr_prowlarr_state", "arr_prowlarr_last_id", "arr_prowlarr_last_event_at", "arr_prowlarr_counted",
                     # The marker of a change of the indexers' status the background loop stored (several a day).
                     "arr_prowlarr_status_changed",
                     "arr_sonarr_titles", "arr_radarr_titles", "arr_sonarr_titles_version", "arr_radarr_titles_version",
                     # The counts of missing and cutoff and Bazarr's languages, stored with their time by every sync.
                     "arr_sonarr_counts", "arr_radarr_counts", "arr_lidarr_counts", "arr_readarr_counts",
                     "arr_bazarr_missing_languages",
                     "seerr_state",
                     # The webhooks' watcher: the last state seen per source, the day of the summary (webhooks/watch.py).
                     "webhook_state_", "webhook_summary_sent",
                     # What Jellyscope finds out about Seerr by itself with every sync.
                     "seerr_images", "seerr_web", "seerr_posters_retry",
                     # The state of the music sync (every hour).
                     "music_state", "music_full_pass", "music_vanished_libraries",
                     # The same for the books sync.
                     "books_state", "books_full_pass", "books_vanished_libraries",
                     # The mark of rewritten plays (note_plays_rewritten) - every forgetting or tidy-up.
                     "plays_rewritten")


# Name endings whose value may be printed. Numbers, switches, the server's
# address - none of it says anything about anybody.
SAFE_SUFFIXES = ("enabled", "host", "port", "tls", "time", "interval",
                 "minutes", "days", "keep", "concurrency", "zoom",
                 "language", "skin", "source", "generation", "capacity",
                 "unit", "path", "mappings", "timezone")


def _is_secret(key: str) -> bool:
    return any(part in key for part in SECRET_PARTS)


def _value_may_be_logged(key: str) -> bool:
    """May the value be printed for this setting too?

    The list is **inverted** on purpose: it allows, it does not forbid.
    Forbidding means having to know in advance every secret that ever comes,
    and the one that gets forgotten is printed into the log in full. This way
    a new setting stays silent until somebody consciously says it may be shown.

    It is not only about passwords. `notify_smtp_recipient` is an e-mail address and
    `notify_smtp_user` an account name - neither belongs in a log that gets
    forwarded when something goes wrong.
    """
    # An address may carry a name and a password (a reverse proxy with basic authentication).
    if _is_secret(key) or key.endswith("_url"):
        return False
    if key in DEFAULT_SETTINGS:
        return True
    # Notification keys come into being only at run time (notify_<channel>_<field>),
    # so they are recognised by the end of the name.
    return key.rsplit("_", 1)[-1] in SAFE_SUFFIXES


def _log_change(key: str, old: str, new: str) -> None:
    """A line in the log about a changed setting. Silent without a change."""
    if old == new or any(key.startswith(p) or key == p for p in UNLOGGED_SETTINGS):
        return
    if not _value_may_be_logged(key):
        log.info("setting %s changed", key)
        return
    log.info("setting %s: %s -> %s", key, old or "(empty)",
             new or "(empty)")


# The mark of plays deleted or rewritten outside the collector and outside a task the tasks' log records
# (forgetting a viewer, tidying the history from Settings, a title deleted, the history of a replaced file moved):
# the plays' marker (stats.plays_state) carries it, so an open page draws its cards over plays again. A stamp
# that only grows, so two actions in a row move the marker twice; not written into the log (UNLOGGED_SETTINGS).
PLAYS_REWRITTEN_KEY = "plays_rewritten"


def note_plays_rewritten() -> None:
    """Called after the plays were deleted or rewritten (committed already: a second connection would wait for
    the first one's lock)."""
    set_setting(PLAYS_REWRITTEN_KEY, str(time.time_ns()))


@contextmanager
def _writing_settings(values: dict[str, str]) -> Iterator[None]:
    """Around a write of the settings: once it went through, the memory has them too."""
    global _settings_cache, _settings_writes, _settings_being_written
    with _settings_guard:
        _settings_being_written += 1
        writes = _settings_writes
    written = False
    try:
        yield
        written = True
    finally:
        with _settings_guard:
            _settings_being_written -= 1
            alone = writes == _settings_writes and not _settings_being_written
            _settings_writes += 1
            if _settings_cache is not None and written:
                _settings_cache = {**_settings_cache, **values} if alone else None


def set_settings(values: dict[str, str]) -> None:
    """Writes several settings in one transaction - a reader sees all of them changed or none (get_settings_together)."""
    # The old values are read before the write - otherwise there is nothing to
    # compare with, and the log would report a change even where nothing changed.
    old = {key: get_setting(key, "") for key in values}
    with _writing_settings(values), connect() as conn:
        for key, value in values.items():
            conn.execute(
                """
                INSERT INTO settings (key, value) VALUES (?, ?)
                ON CONFLICT (key) DO UPDATE SET value = excluded.value
                """,
                (key, value),
            )
    for key, value in values.items():
        _log_change(key, str(old[key] or ""), str(value or ""))


def set_setting(key: str, value: str) -> None:
    set_settings({key: value})


# What .env.example has in place of the key, today's and the one until 1.8 (tests/test_env_example.py reads the file).
PLACEHOLDER_KEYS = ("paste-your-api-key-here", "sem-vloz")


def seed_from_env() -> None:
    """The first filling of the Jellyfin connection from .env.

    The address and the key used to be read from .env at every start. Now
    they live in the database and are changed from the web - but whoever used
    the application already still has them only in .env. So they are copied
    over once at the first start.

    The condition "only when the value in the database is empty" matters:
    without it .env would overwrite at every start what the user set on the web.
    A placeholder is no key: neither from the file, nor one an earlier start has stored.
    """
    for setting_key, env_key in (("jellyfin_url", "JELLYFIN_URL"),
                                 ("jellyfin_api_key", "JELLYFIN_API_KEY")):
        stored = get_setting(setting_key, "").strip()
        if stored and not stored.startswith(PLACEHOLDER_KEYS):
            continue
        value = os.environ.get(env_key, "").strip().rstrip("/")
        if value.startswith(PLACEHOLDER_KEYS):
            value = ""
        if value != stored:
            set_setting(setting_key, value)


def jellyfin_connection() -> tuple[str, str]:
    """Jellyfin's address and API key - the one place to take them from, both from one moment."""
    url, key = get_settings_together("jellyfin_url", "jellyfin_api_key")
    return url.strip().rstrip("/"), key.strip()


def get_int_setting(key: str, minimum: int, maximum: int, fallback: int) -> int:
    """A number from the settings, clamped to sensible limits.

    The user can write anything into the form. Never trust input - not even
    your own.
    """
    try:
        value = int(float(get_setting(key)))
    except (TypeError, ValueError):
        return fallback
    return max(minimum, min(maximum, value))


# ---------------------------------------------------------------------------
# Small helpers, so the code does not repeat the same over and over
# ---------------------------------------------------------------------------

def query_all_in(sql: str, values: Any, before: tuple = (), batch: int = 400) -> list[dict[str, Any]]:
    """A query with a list of values in `IN (...)`: `sql` has one `{}` in place of the question marks.

    A long list is sent in batches - databases have a ceiling on the number
    of parameters of one query (older SQLite 999). `before` are the
    parameters that stand in the query before the list. An empty list = no
    query.

        db.query_all_in("SELECT id FROM items WHERE type = ? AND id IN ({})", ids, ("Movie",))
    """
    values = list(values)
    result: list[dict[str, Any]] = []
    for start in range(0, len(values), batch):
        chunk = values[start:start + batch]
        result += query_all(sql.format(", ".join("?" * len(chunk))), (*before, *chunk))
    return result


def query_all(sql: str, params: Any = ()) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [dict(row) for row in rows]


def query_iter(sql: str, params: Any = ()) -> Iterator[dict[str, Any]]:
    """Like query_all, only row by row: a big result is not held in memory twice (rows and dicts).

    For queries with hundreds of thousands of rows (the analysis of listening over the whole history). The
    connection stays open until the result is read to the end - so read it right away, do not keep the
    generator for later.
    """
    with connect() as conn:
        for row in conn.execute(sql, params):
            yield dict(row)


def folded(text: Any) -> str:
    """Text for searching and sorting: case and diacritics do not matter ("Okrajové" = "okrajove")."""
    decomposed = unicodedata.normalize("NFKD", str(text or "").strip().casefold())
    return "".join(char for char in decomposed if not unicodedata.combining(char))


# What follows a search pattern from like_contains() in the query: `name LIKE ? ESCAPE '!'`.
LIKE_ESCAPE = "ESCAPE '!'"


def like_contains(text: str) -> str:
    """A LIKE pattern "anywhere inside" for text a person typed: %, _ and ! in it are ordinary characters.

    For `LIKE ? ESCAPE '!'` (LIKE_ESCAPE). An exclamation mark, not a backslash: that would break the literal on
    PostgreSQL with standard_conforming_strings=off (see api._history_prefilter).
    """
    return "%" + text.replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"


def contains(text: str, *columns: str) -> tuple[str, list[str]]:
    """The condition "one of the columns holds the text, whatever the case" and its parameters.

    LIKE sees to the case by itself, but SQLite's only for ASCII letters: "čtyřlístek" did not find "Čtyřlístek" - nor
    any other title that starts with such a letter, typed small. A text with one is compared in lower case on both sides
    there; the others, most of them, are left to LIKE - several times faster over a long history.
    """
    column = "{}"
    if not text.isascii() and current_dialect() == "sqlite":
        column, text = "lower_all({})", text.lower()
    return ("(" + " OR ".join(f"{column.format(name)} LIKE ? {LIKE_ESCAPE}" for name in columns) + ")",
            [like_contains(text)] * len(columns))


def query_one(sql: str, params: Any = ()) -> dict[str, Any] | None:
    with connect() as conn:
        row = conn.execute(sql, params).fetchone()
    return dict(row) if row is not None else None


def query_value(sql: str, params: Any = (), default: Any = 0) -> Any:
    """The first column of the first row - typically for `SELECT COUNT(*) ...`."""
    with connect() as conn:
        row = conn.execute(sql, params).fetchone()
    if row is None:
        return default

    # PostgreSQL returns a dict, SQLite a row that can be read by position too.
    # We take the first value regardless of what the column is called.
    value = next(iter(dict(row).values()))
    return default if value is None else value
