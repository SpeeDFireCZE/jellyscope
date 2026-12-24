"""Sonarr's live state: the queue, the calendar and health - and the counts of missing and cutoff.

Unlike the history (sync.py) this is not stored: it is "how it looks right now" and in an hour it
would not hold. The *Arr page asks when shown - but through a one-minute cache (`CACHE`), so
reloading the page or switching the period does not flood Sonarr with requests, and every request waits
at most LIVE_TIMEOUT (3 s): the page waits for it.

The counts of missing and cutoff are not asked here: a big Sonarr counts them for long (the cutoff took
over 20 s, 23. 11. 2026), so the sync counts them (services.count_wanted) and this only adds the stored
ones with their time, on every read.

An unavailable Sonarr does not bring the page down: `live_state` returns `available: False` and the
error (without the key, translated), the statistics from the database still show.
"""
from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime, timedelta
from typing import Any

from ... import db, formatting, i18n
from ...services import LIVE_TIMEOUT, integer, settings_fingerprint, stored_counts, utc_time
from .client import SETTINGS_PREFIX, SonarrClient, SonarrError

TTL = 60.0          # seconds in the cache
CALENDAR_DAYS = 7
# {"sonarr": (when loaded - time.monotonic(), the address and the key's fingerprint, state, error)}.
# The address and the key are in it because of a change in Settings: a fix = a new load at once. The
# key only as a fingerprint (sha256) - the cache is not to hold the key a second time. A dict with one
# item, not a variable: tests empty it from outside (`CACHE.clear()`) and fill it with a prepared state.
CACHE: dict[str, tuple[float, str, dict[str, Any], SonarrError | None]] = {}


def _episode(record: dict[str, Any]) -> str:
    embedded = record.get("episode")
    episode = (embedded if isinstance(embedded, dict) else None) or record
    season, number = episode.get("seasonNumber"), episode.get("episodeNumber")
    return f"S{season:02d}E{number:02d}" if isinstance(season, int) and isinstance(number, int) else ""


def _title(record: dict[str, Any]) -> str:
    series = record.get("series")
    return str((series.get("title") if isinstance(series, dict) else None) or record.get("title") or "?")


def _title_id(record: dict[str, Any]) -> int | None:
    """The series' id in Sonarr (`seriesId`): by it the card finds the series in the library."""
    return integer(record.get("seriesId"), None)


def _queue(answer: dict[str, Any]) -> dict[str, Any]:
    """The count of items in the queue, those with an error or a warning (and why), and how many were not looked at:
    the live state reads the queue's first page, sorted by the time left - one stuck in the import comes last."""
    raw = answer.get("records")
    records = [r for r in raw if isinstance(r, dict)] if isinstance(raw, list) else []
    with_error = []
    for r in records:
        state = str(r.get("trackedDownloadStatus") or "").lower()
        if state not in ("warning", "error") and str(r.get("status") or "").lower() not in ("failed", "warning"):
            continue
        # An odd value (a text where a list belongs, a number in the list) is skipped, not an error of the whole state.
        statuses = [s for s in r.get("statusMessages") or [] if isinstance(s, dict)] if isinstance(r.get("statusMessages"), list) else []
        messages = [m for s in statuses for m in (s.get("messages") if isinstance(s.get("messages"), list) else [])] \
            or [s.get("title") for s in statuses if s.get("title")]
        with_error.append({
            "title": _title(r),
            "title_id": _title_id(r),
            "episode": _episode(r),
            "state": str(r.get("trackedDownloadState") or r.get("status") or ""),
            "message": str(r.get("errorMessage") or "; ".join(str(m) for m in messages[:2])),
        })
    count = integer(answer.get("totalRecords"), None) or len(records)
    return {"count": count, "with_error": with_error, "unchecked": max(0, count - len(records))}


def _calendar(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Which episodes air (by `airDateUtc`), the nearest first."""
    result = []
    for r in records:
        if not isinstance(r, dict):
            continue
        result.append({"title": _title(r), "title_id": _title_id(r), "episode": _episode(r),
                       "at": utc_time(r.get("airDateUtc")), "kind": "", "has_file": bool(r.get("hasFile"))})
    return sorted(result, key=lambda r: (r["at"] or "", r["title"]))


def _today() -> str:
    """Where the calendar starts: midnight in the app's zone, not this very moment - what aired this morning belongs to
    today too, and only that can be "in the library" already."""
    midnight = datetime.now(UTC).astimezone(formatting.zone()).replace(hour=0, minute=0, second=0, microsecond=0)
    return midnight.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _empty() -> dict[str, Any]:
    return {"available": False, "error": "", "queue": None, "missing": None, "cutoff": None,
            "calendar": None, "health": None}


async def _load(url: str, key: str) -> tuple[dict[str, Any], SonarrError | None]:
    """Three requests at once. What fails stays None (unknown); if everything fails, Sonarr is unavailable.

    None, not zero: "0 in the queue" or "nothing airs" after a failed request would be a claim nobody
    checked. The returned error is the first one that happened - even when the rest loaded.
    """
    state = _empty()
    start, end = _today(), (datetime.now(UTC) + timedelta(days=CALENDAR_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        client = SonarrClient(url, key, timeout=LIVE_TIMEOUT)
    except SonarrError as error:             # an invalid stored address
        return state, error
    async with client as c:
        results = await asyncio.gather(c.queue(), c.calendar(start, end), c.health(), return_exceptions=True)
    errors = [r for r in results if isinstance(r, BaseException)]
    for error in errors:
        if not isinstance(error, (SonarrError, ValueError, TypeError, AttributeError)):
            raise error            # an error in the program, not in the app: let it show
    first = next((e if isinstance(e, SonarrError) else SonarrError("{reason}", reason=i18n.error_text(e)) for e in errors), None)
    if len(errors) == len(results):
        return state, first
    queue, calendar, health = (None if isinstance(r, BaseException) else r for r in results)
    state["available"] = True
    state["queue"] = _queue(queue) if isinstance(queue, dict) else None
    state["calendar"] = _calendar(calendar) if isinstance(calendar, list) else None
    state["health"] = [{"type": str(h.get("type") or ""), "message": str(h.get("message") or ""),
                        "source": str(h.get("source") or ""), "wiki_url": str(h.get("wikiUrl") or "")}
                       for h in health if isinstance(h, dict)] if isinstance(health, list) else None
    return state, first


async def live_state() -> dict[str, Any]:
    """Sonarr's state now (from the cache, if it is younger than a minute).

    The error is translated only here, on every read: the cache is shared by everyone and everyone is
    to read it in their own language. The counts of missing and cutoff come from the last sync
    (`missing`, `missing_at`, `cutoff`, `cutoff_at`; None and "" = not counted yet).
    """
    url, key = db.get_settings_together(f"{SETTINGS_PREFIX}_url", f"{SETTINGS_PREFIX}_api_key")
    fingerprint = settings_fingerprint(url, key)
    cached = CACHE.get("sonarr")
    if cached and cached[1] == fingerprint and time.monotonic() - cached[0] < TTL:
        _, _, state, error = cached
    else:
        state, error = await _load(url, key)
        CACHE["sonarr"] = (time.monotonic(), fingerprint, state, error)
    return {**state, **stored_counts(SETTINGS_PREFIX, fingerprint), "error": error.translated() if error else ""}
