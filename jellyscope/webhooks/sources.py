"""The events of the places where things happen: the data of each event put together in one place.

The collector, the syncs, the task log, the version check and the sign-in brakes call these after their own work is
written; each hands its event to delivery.emit, which never waits nor raises. A place with nothing to tell (no new
title, a task that ended well) calls nothing.
"""
from __future__ import annotations

import functools
import logging
import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any, TypeVar

from .. import db, services
from . import delivery

log = logging.getLogger(__name__)

LIBRARY_ITEMS = 50          # titles listed in one library.added; the count covers all
FRESH_HOURS = 6             # the least window of news in a history or among requests (the first sync of a big one)
FRESH_OVERLAP = timedelta(hours=1)      # the window reaches this far before the previous sync...
FRESH_LONGEST = timedelta(days=8)       # ...but never further back (the longest sync interval is 7 days)
MAX_PER_RUN = 20            # at most this many messages from one sync run of one app (all its pages together)
RUN_WINDOW = timedelta(minutes=10)      # the pages of one run come within this time

_Function = TypeVar("_Function", bound=Callable[..., Any])
_budget: dict[str, tuple[datetime, int]] = {}
_budget_lock = threading.Lock()


def _guarded(function: _Function) -> _Function:
    """A webhook's event must never break the place it comes from (the collector's write, a sync, a sign-in): an error
    here is logged and swallowed."""
    @functools.wraps(function)
    def guarded(*args: Any, **kwargs: Any) -> Any:
        try:
            return function(*args, **kwargs)
        except Exception:  # noqa: BLE001
            log.exception("webhooks: %s failed", function.__name__)
            return None
    return guarded  # type: ignore[return-value]


def _method(play_method: Any) -> str:
    return "transcode" if str(play_method or "").lower() == "transcode" else "direct"


@_guarded
def playback_started(session: dict[str, Any], item: dict[str, Any], resumed: bool = False) -> None:
    """A playback the collector has just written, or a closed one it opened again (`resumed`)."""
    delivery.emit("playback.started", {
        "user": session.get("UserName") or "",
        "item": {"name": item.get("Name") or "", "type": item.get("Type") or "", "series": item.get("SeriesName") or "",
                 "season": item.get("ParentIndexNumber"), "episode": item.get("IndexNumber")},
        "client": session.get("Client") or "", "device": session.get("DeviceName") or "",
        "method": _method((session.get("PlayState") or {}).get("PlayMethod")), "resumed": resumed})


@_guarded
def playback_stopped(rows: list[dict[str, Any]]) -> None:
    """The playbacks the collector has just closed (their rows as they were, with the item's season and episode)."""
    for row in rows:
        delivery.emit("playback.stopped", {
            "user": row.get("user_name") or "",
            "item": {"name": row.get("item_name") or "", "type": row.get("item_type") or "",
                     "series": row.get("series_name") or "", "season": row.get("parent_index_number"),
                     "episode": row.get("index_number")},
            "client": row.get("client") or "", "device": row.get("device_name") or "",
            "method": _method(row.get("play_method")), "watched_seconds": int(row.get("watched_seconds") or 0)})


def _added(listed: list[dict[str, Any]], count: int) -> None:
    if count:
        delivery.emit("library.added", {"count": count, "items": listed[:LIBRARY_ITEMS]})


@_guarded
def library_added(item_ids: list[str]) -> None:
    """The movies and episodes a quick sync added: one message for the run."""
    if not item_ids:
        return
    rows = db.query_all_in(
        "SELECT i.name, i.type, i.series_name, i.production_year, l.name AS library FROM items i"
        " LEFT JOIN libraries l ON l.id = i.library_id WHERE i.id IN ({}) ORDER BY i.date_created DESC, i.name",
        item_ids[:LIBRARY_ITEMS])
    _added([{"name": r["name"] or "", "type": r["type"] or "", "series": r["series_name"] or "",
             "year": r["production_year"], "library": r["library"] or ""} for r in rows], len(item_ids))


@_guarded
def music_added(album_ids: list[str]) -> None:
    """The albums a music sync added."""
    if not album_ids:
        return
    rows = db.query_all_in(
        "SELECT a.name, a.artist, a.year, l.name AS library FROM music_album a LEFT JOIN libraries l ON l.id = a.library_id"
        " WHERE a.id IN ({}) ORDER BY a.name", album_ids[:LIBRARY_ITEMS])
    _added([{"name": r["name"] or "", "type": "MusicAlbum", "series": r["artist"] or "", "year": r["year"],
             "library": r["library"] or ""} for r in rows], len(album_ids))


@_guarded
def books_added(book_ids: list[str]) -> None:
    """The books and audiobooks a books sync added."""
    if not book_ids:
        return
    rows = db.query_all_in(
        "SELECT b.name, b.kind, b.series, b.year, l.name AS library FROM book b LEFT JOIN libraries l ON l.id = b.library_id"
        " WHERE b.id IN ({}) ORDER BY b.name", book_ids[:LIBRARY_ITEMS])
    _added([{"name": r["name"] or "", "type": r["kind"] or "", "series": r["series"] or "", "year": r["year"],
             "library": r["library"] or ""} for r in rows], len(book_ids))


@_guarded
def task_failed(scan_id: int, message: str) -> None:
    """A task that ended with an error (its row in scan_log) - once per change: only when the previous run of the same
    kind did not fail (a task failing every 15 minutes through a night of Jellyfin's outage is one message)."""
    task = str(db.query_value("SELECT kind FROM scan_log WHERE id = ?", (scan_id,), default="") or "")
    previous = db.query_value("SELECT status FROM scan_log WHERE kind = ? AND id < ? AND finished_at IS NOT NULL"
                              " ORDER BY id DESC LIMIT 1", (task, scan_id), default="")
    if previous != "error":
        delivery.emit("jellyscope.task.failed", {"task": task, "message": message})


def items_by_library() -> dict[str, str]:
    """Every item's library (id -> library id): the state before a full sync (full_sync_added)."""
    return {str(r["id"]): str(r["library_id"] or "") for r in db.query_all("SELECT id, library_id FROM items")}


@_guarded
def full_sync_added(known: dict[str, str]) -> None:
    """The titles a full sync added to a library that had titles before it (the first sync of a library is no news)."""
    libraries = set(known.values())
    library_added([item for item, library in items_by_library().items() if item not in known and library in libraries])


@_guarded
def update_found(version: str, current: str) -> None:
    """A newer version than the running one - once per version, even across restarts."""
    if db.get_setting("webhook_state_update", "") == version:
        return
    db.set_setting("webhook_state_update", version)
    delivery.emit("jellyscope.update.available", {"version": version, "current": current})


@_guarded
def address_blocked(block: dict[str, Any]) -> None:
    delivery.emit("jellyscope.signin.blocked", {"kind": "address", "address": block["ip"], "level": block["level"],
                                                "seconds": block["seconds"], "permanent": block["permanent"]})


@_guarded
def name_blocked(name: str, blocks: int, seconds: float) -> None:
    """A block of a name that belongs to an account (a name without one may be a mistyped password - never sent)."""
    delivery.emit("jellyscope.signin.blocked", {"kind": "name", "name": name, "blocks": blocks,
                                                "seconds": int(seconds)})


def _moment(text: Any) -> datetime | None:
    try:
        return datetime.strptime(str(text or ""), db.TIME_FORMAT).replace(tzinfo=UTC)
    except ValueError:
        return None


def _fresh_since(state_key: str, now: datetime) -> datetime:
    """Where news begins: since the app's previous sync (with an overlap), at least FRESH_HOURS back, at most
    FRESH_LONGEST - a sync every 12 hours must not lose half of its records, a month of downtime is old news."""
    window = timedelta(hours=FRESH_HOURS)
    previous = _moment(services.read_state(state_key).get("at"))
    if previous is not None:
        window = max(window, min(now - previous + FRESH_OVERLAP, FRESH_LONGEST))
    return now - window


def _fresh(when: Any, since: datetime) -> bool:
    moment = _moment(when)
    return moment is not None and moment >= since


def _allowed(app: str, wanted: int, now: datetime) -> int:
    """How many of `wanted` messages the app's current run may still send (MAX_PER_RUN over all its pages)."""
    with _budget_lock:
        start, used = _budget.get(app, (now, 0))
        if now - start > RUN_WINDOW:
            start, used = now, 0
        allowed = max(0, min(wanted, MAX_PER_RUN - used))
        _budget[app] = (start, used + allowed)
        return allowed


@_guarded
def arr_history(app: str, rows: list[dict[str, Any]], imported: frozenset[str], failed: frozenset[str]) -> None:
    """New records of an *Arr app's history: a fresh import or failure each a message, the newest first, at most
    MAX_PER_RUN of them; the rest only in the log."""
    now = datetime.now(UTC)
    wanted, since = imported | failed, _fresh_since(f"arr_{app}_state", now)
    chosen = sorted((r for r in rows if r.get("event_type") in wanted and _fresh(r.get("happened_at"), since)),
                    key=lambda r: str(r.get("happened_at") or ""), reverse=True)
    allowed = _allowed(app, len(chosen), now)
    if len(chosen) > allowed:
        log.info("webhooks: %s - %s more history records not sent", app, len(chosen) - allowed)
    for record in chosen[:allowed]:
        data = {"app": app, "title": record.get("title") or "", "quality": record.get("quality") or ""}
        data.update({extra: record[extra] for extra in ("episode", "artist", "author") if record.get(extra)})
        if record["event_type"] in imported:
            delivery.emit("arr.download.imported", data | {"size_bytes": record.get("size_bytes")})
        else:
            delivery.emit("arr.download.failed", data | {"reason": record.get("reason") or ""})


# The states of a Seerr request (its `status`); a title in the library (media status 5) is "available".
SEERR_STATES = {1: "pending", 2: "approved", 3: "declined", 4: "failed", 5: "completed"}


def seerr_state(status: Any, media_status: Any) -> str:
    if media_status == 5:
        return "available"
    return SEERR_STATES.get(status, str(status or ""))


def _request(row: dict[str, Any]) -> dict[str, Any]:
    return {"title": row["title"] or "", "type": row["media_type"] or "", "requested_by": row["requester_name"] or ""}


@_guarded
def seerr_changes(changes: list[tuple[int, str, str, str]]) -> None:
    """New Seerr requests and changes of their state, after the sync filled the titles in. A new one only when fresh
    (a newly connected Seerr lists its whole past); at most MAX_PER_RUN of each kind."""
    if not changes:
        return
    rows = {r["id"]: r for r in db.query_all_in(
        "SELECT id, title, media_type, requester_name, created_at FROM seerr_request WHERE id IN ({})",
        [change[0] for change in changes])}
    now = datetime.now(UTC)
    since = _fresh_since("seerr_state", now)
    new = [c for c in changes if c[1] == "new" and c[0] in rows and _fresh(rows[c[0]]["created_at"], since)]
    moved = [c for c in changes if c[1] == "status" and c[0] in rows]
    chosen = (new + moved)[:MAX_PER_RUN]          # called once per sync run
    for request_id, kind, before, state in chosen:
        if kind == "new":
            delivery.emit("seerr.request.new", _request(rows[request_id]) | {"status": state})
        else:
            delivery.emit("seerr.request.status", _request(rows[request_id]) | {"from": before, "to": state})
    if len(new) + len(moved) > len(chosen):
        log.info("webhooks: %s - %s more history records not sent", "seerr", len(new) + len(moved) - len(chosen))


@_guarded
def arr_sync(app: str, before: str, result: str, error: Exception | None) -> None:
    """An *Arr app's sync went from working to failing, or back."""
    if result == "error" and before != "error":
        delivery.emit("arr.sync.failed", {"app": app, "error": str(error) if error else ""})
    elif result == "ok" and before == "error":
        delivery.emit("arr.sync.recovered", {"app": app})
