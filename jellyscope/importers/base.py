"""The import's shared helpers: time, record keys, the guard "we only read from Jellyfin", building and writing a row, splitting an episode title.

Part of the package importers (see jellyscope/importers/__init__.py)."""
from __future__ import annotations

import functools
import logging
import math
import re
import threading
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from .. import db, i18n, languages
from ..i18n import TranslatableError

log = logging.getLogger("jellyscope.importers")

# The records nothing in the library belongs to, though they can be a film or an episode - those whose kind says so, and
# those of an import that does not know it (the FROM and WHERE of a query over `playback p`). The library (`items`) has no
# songs, books, home videos, channels nor trailers, so such a play is no orphan: looked for by its name it became a play
# of a film ("Interstellar" the song, "Nova" the channel), and looked up in Jellyfin it got its own name for a series
# after every library sync (the audit of 22 Dec 2026). The NOT EXISTS clauses concern rows whose kind is missing or wrong:
# one whose item is a known track in `music_track` is paired by the music sync, a known book in `book` by the books sync.
ORPHANS = ("FROM playback p LEFT JOIN items i ON i.id = p.item_id"
           " WHERE p.item_id IS NOT NULL AND p.item_id != '' AND i.id IS NULL"
           " AND (p.item_type IS NULL OR p.item_type IN ('', 'Movie', 'Episode', 'Series', 'Season'))"
           " AND NOT EXISTS (SELECT 1 FROM music_track hs WHERE hs.id = p.item_id)"
           " AND NOT EXISTS (SELECT 1 FROM book bk WHERE bk.id = p.item_id)")
# Of them those with a name.
NAMED_ORPHANS = f"{ORPHANS} AND p.item_name IS NOT NULL AND p.item_name != ''"


class ImportError_(TranslatableError):
    """An import error worth showing to the user - a key and its values (i18n.TranslatableError)."""


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

# The longest play an import believes (audit 14 Dec 2026, A4-03): 'inf' aborted the whole import (OverflowError in
# timedelta), absurd values spoiled every statistic. A duration that is no number, not positive or longer is none.
MAX_IMPORTED_SECONDS = 7 * 24 * 3600


def duration_seconds(value: Any) -> int:
    """A play's duration from an import, in whole seconds; 0 = none or not believable."""
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return 0
    if not math.isfinite(seconds) or not 0 < seconds <= MAX_IMPORTED_SECONDS:
        return 0
    return int(seconds)


# A play before Jellyfin's forefathers or from tomorrow is a damaged record (.NET writes an empty date as the year 1),
# and it must not end the import of the others: at the edges of the calendar the arithmetic raises.
OLDEST_PLAY = datetime(1990, 1, 1, tzinfo=UTC)


def _parse_time(raw: Any) -> str | None:
    """Convert a time from a foreign format to our single shape. None = it is none, or nobody could have played then.

    Every tool writes time a little differently. Converting to one shape right at the input is the same
    principle as with language codes - normalisation.
    """
    if raw is None:
        return None

    text = str(raw).strip()
    if not text:
        return None

    # An offset (+02:00, -05:00, Z) is applied, not cut off: a negative one used to lose the record, a positive one
    # moved the play by its hours (audit 14 Dec 2026, A4-11). A time without one is UTC, as before. Fractions of a
    # second beyond six digits (Jellystat writes seven) are dropped first - fromisoformat takes at most six.
    iso = re.sub(r"(\.\d{1,6})\d*", r"\1", text.replace("Z", "+00:00"))
    candidate = text.replace("T", " ").split(".", 1)[0].strip()
    parsed = None
    for read in (lambda: datetime.fromisoformat(iso), *(lambda pattern=pattern: datetime.strptime(candidate, pattern)
                                                        for pattern in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"))):
        try:
            parsed = read()
            break
        except ValueError:
            continue
    if parsed is None:
        return None
    try:
        parsed = parsed.astimezone(UTC) if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)
    except OverflowError:
        return None
    if not OLDEST_PLAY <= parsed <= datetime.now(UTC) + timedelta(days=1):
        return None
    return parsed.strftime(db.TIME_FORMAT)


def plain(value: Any) -> Any:
    """A value of a foreign file as a column takes it: None for a list or an object where a text or a number belongs."""
    return None if isinstance(value, (list, dict)) else value


def _insert(rows: list[tuple[Any, ...]]) -> int:
    if not rows:
        return 0
    with db.connect() as conn:
        conn.executemany(
            """
            INSERT INTO playback (
                session_key, user_id, user_name, item_id, item_name, item_type,
                series_name, library_id, client, device_name, play_method,
                audio_language, started_at, last_seen_at, ended_at,
                watched_seconds, paused_seconds, is_active
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0,0)
            """,
            rows,
        )
    return len(rows)


# What the column with the track's language may be called. The plugin's basic table does not have it, but
# some versions and custom changes do - and when the value arrives, it would be a pity to throw it away.
# It is compared in lower case without underscores, so the spelling does not matter.
LANGUAGE_COLUMNS = ("audiolanguage", "audiostreamlanguage", "language",
                    "audiolang", "audio")


def _language_from_source(data: dict[str, Any]) -> str | None:
    """Take the track's language from the row, if the source sends it at all."""
    for key, value in data.items():
        compared = str(key).lower().replace("_", "").replace(" ", "")
        if compared in LANGUAGE_COLUMNS and value:
            code = languages.normalize(str(value))
            if code and code != languages.UNKNOWN:
                return code
    return None


def _build_row(
    key: str,
    user_id: str | None,
    item_id: str | None,
    started_at: str,
    duration: int,
    item_type: str | None,
    item_name: str | None,
    client: str | None,
    device: str | None,
    method: str | None,
    users: dict[str, str],
    items: dict[str, dict[str, Any]],
    user_name: str | None = None,
    audio_language: str | None = None,
    series_name: str | None = None,
) -> tuple[Any, ...]:
    """Build one history row in the shape of our table.

    The order in which the user's name and the item's type are looked for is not random: our own tables
    are the most reliable, then what the source sent, and only last "?". Thanks to that one can import
    even before the app connects to Jellyfin at all - the names are filled in later, see
    refresh_playback_metadata().
    """
    item_row = items.get(item_id or "") or {}
    ended = (
        datetime.strptime(started_at, db.TIME_FORMAT) + timedelta(seconds=duration)
    ).strftime(db.TIME_FORMAT)

    return (
        key,
        user_id,
        users.get(user_id or "") or user_name or "?",
        item_id,
        item_row.get("name") or item_name or "?",
        item_row.get("type") or item_type,
        # The series' name: our library is authoritative, but when we know nothing about the item yet
        # (typically an import before the first sync), what the source sent is taken.
        item_row.get("series_name") or series_name,
        item_row.get("library_id"),
        client,
        device,
        method,
        # The language the source sent takes precedence - it says what the viewer REALLY listened to. Some
        # versions of the Playback Reporting plugin store it; most sources do not.
        #
        # When the source does not have it, the file's default track is left - and when we do not know
        # even that, it stays empty. We invent nothing on purpose: a made-up value is worse than none.
        audio_language or item_row.get("default_audio_language"),
        started_at,
        ended,
        ended,
        duration,
    )


# ---------------------------------------------------------------------------
# The guard: we only read from Jellyfin
# ---------------------------------------------------------------------------
#
# Jellyscope **never changes** Jellyfin. Everything else is plain GET requests, where that holds by itself.
# The only exception is this plugin: its query interface is POST, because the SQL is sent to it in the
# request's body.
#
# A POST by itself changes nothing - what is sent in it does. So that no command other than reading gets
# here by mistake (say in a later change), every query goes through this sieve. Better the import refuses
# to work than writes into someone else's database.

FORBIDDEN_WORDS = (
    "INSERT", "UPDATE", "DELETE", "DROP", "ALTER", "CREATE", "REPLACE",
    "TRUNCATE", "ATTACH", "DETACH", "PRAGMA", "VACUUM", "REINDEX", "GRANT",
)


def read_only(sql: str) -> str:
    """Let through only a single SELECT query. Refuse anything else."""
    cleaned = " ".join(sql.split()).rstrip(";").strip()

    if not cleaned.upper().startswith("SELECT"):
        raise ImportError_(
            "Internal safeguard: only a SELECT may be sent to Jellyfin."
        )
    # A semicolon in the middle would mean several commands in a row.
    if ";" in cleaned:
        raise ImportError_(
            "Internal safeguard: the query must not hold more than one command."
        )

    words = set(cleaned.upper().replace("(", " ").replace(")", " ").split())
    found = sorted(words & set(FORBIDDEN_WORDS))
    if found:
        raise ImportError_(
            f"Internal safeguard: the query holds writing commands {found}."
        )
    return cleaned


# ---------------------------------------------------------------------------
# Splitting an episode title
# ---------------------------------------------------------------------------
#
# How Jellystat and Playback Reporting compose an episode's title:
#
#     "Seal Team 6 - s02e07 - 7. epizoda"
#     "Nadace - s02e10 - Mýty o stvoření"
#
# It holds everything we need to identify the episode unambiguously: the series, the season and the
# number. Looking up **the whole string** in the library makes no sense - there the episode is called
# only "7. epizoda". The series ends in a visible character (the title is stripped): `.+?` tried every length of
# it against a long run of spaces (seconds for one title), `.*?\S` skips the lengths that end in a space.
_EPISODE_TITLE = re.compile(
    r"^(?P<series>.*?\S)\s*[-–]\s*s(?P<season>\d{1,3})e(?P<episode>\d{1,4})"
    r"(?:\s*[-–]\s*(?P<name>.*))?$",
    re.I,
)


def split_episode_title(title: Any) -> dict[str, Any] | None:
    """Take the series, the season, the episode and the episode's name out of a composed title."""
    if not title:
        return None
    match = _EPISODE_TITLE.match(str(title).strip())
    if not match:
        return None
    series = match.group("series").strip(" -–")
    if not series:
        return None
    return {
        "series": series,
        "season": int(match.group("season")),
        "episode": int(match.group("episode")),
        "name": (match.group("name") or "").strip(),
    }


# One import at a time (the final review of 14 Dec 2026). The store phase reads the keys already there and then
# writes, in a thread since A4-01: two imports at once - a double click on a big upload, two administrators - each
# missed the other's rows and every play was stored twice. A second one is refused at once, not queued: waiting
# minutes for a 200 MB file behind a click nobody meant helps nobody.
ALREADY_IMPORTING = "An import is already running. Wait until it ends and try again."
_importing = threading.Lock()


def one_import_at_a_time(run: Callable[..., Awaitable[dict[str, Any]]]) -> Callable[..., Awaitable[dict[str, Any]]]:
    """An import function that answers ALREADY_IMPORTING while another import runs - before it starts its task log."""
    @functools.wraps(run)
    async def guarded(*args: Any, **kwargs: Any) -> dict[str, Any]:
        if not _importing.acquire(blocking=False):
            return {"status": "error", "message": ALREADY_IMPORTING}
        try:
            return await run(*args, **kwargs)
        finally:
            _importing.release()
    return guarded


def failed_import(scan_id: int, error: BaseException) -> dict[str, Any]:
    """An error nobody expected: into the log, the task's record and the answer for the page."""
    from .. import scanner      # here: the base of the package reaches no other part of the application

    log.exception("the import failed")
    scanner.finish_task_log(scan_id, "error", message=error)
    return {"status": "error", "message": i18n.translate_with("Unexpected error: {error}", None, error=error)}
