"""The events of the places where things happen: the data of each event put together in one place.

The collector, the syncs, the task log, the version check and the sign-in brakes call these after their own work is
written; each hands its event to delivery.emit, which never waits nor raises. A place with nothing to tell (no new
title, a task that ended well) calls nothing.
"""
from __future__ import annotations

import functools
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any, TypeVar

from .. import db, services
from . import delivery

log = logging.getLogger(__name__)

NEWS_OVERLAP = timedelta(hours=1)       # news reaches this far before the previous sync (the clocks may differ)...
NEWS_LONGEST = timedelta(days=8)        # ...but never further back than this (the longest sync interval is 7 days)
MAX_PER_RUN = 20            # at most this many messages from one sync run of one app (all its pages together)

_Function = TypeVar("_Function", bound=Callable[..., Any])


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


# What playback.started said about each running playback, so its playback.stopped says the same: the row keeps no
# season and episode, and an episode not synced yet or a song is in no table that has them (the audit of 22 Dec 2026).
# Lost with a restart - the end is then put together from the row.
_running: dict[int, dict[str, Any]] = {}
RUNNING_KEPT = 500


def _about(session: dict[str, Any], item: dict[str, Any]) -> dict[str, Any]:
    """Who plays what and where. Jellyfin gives a song its disc and track where an episode has its season and number;
    a song's artist stands in `series`, as in library.added."""
    kind = item.get("Type") or ""
    artist = (item.get("AlbumArtist") or ", ".join(item.get("Artists") or ())) if kind == "Audio" else ""
    numbered = kind == "Episode"
    return {"user": session.get("UserName") or "",
            "item": {"name": item.get("Name") or "", "type": kind, "series": item.get("SeriesName") or artist or "",
                     "season": item.get("ParentIndexNumber") if numbered else None,
                     "episode": item.get("IndexNumber") if numbered else None},
            "client": session.get("Client") or "", "device": session.get("DeviceName") or ""}


@_guarded
def playback_started(playback_id: int, session: dict[str, Any], item: dict[str, Any], resumed: bool = False) -> None:
    """A playback the collector has just written, or a closed one it opened again (`resumed`)."""
    _running[playback_id] = about = {"playback_id": playback_id, **_about(session, item)}
    while len(_running) > RUNNING_KEPT:
        del _running[next(iter(_running))]
    delivery.emit("playback.started", {
        **about, "method": _method((session.get("PlayState") or {}).get("PlayMethod")), "resumed": resumed})


@_guarded
def playback_stopped(rows: list[dict[str, Any]]) -> None:
    """The playbacks the collector has just closed (their rows as they were, with the item's season and episode)."""
    for row in rows:
        about = _running.pop(row["id"], None) or {
            "playback_id": row["id"], "user": row.get("user_name") or "",
            "item": {"name": row.get("item_name") or "", "type": row.get("item_type") or "",
                     "series": row.get("series_name") or "", "season": row.get("parent_index_number"),
                     "episode": row.get("index_number")},
            "client": row.get("client") or "", "device": row.get("device_name") or ""}
        delivery.emit("playback.stopped", {
            **about, "method": _method(row.get("play_method")), "watched_seconds": int(row.get("watched_seconds") or 0)})


@_guarded
def task_failed(scan_id: int, message: str) -> None:
    """A task that ended with an error (its row in scan_log) - once per change: only when the previous run of the same
    kind did not fail (a task failing every 15 minutes through a night of Jellyfin's outage is one message). A run a
    restart interrupted says nothing about the task."""
    from ..scanner.task_state import INTERRUPTED     # here: the scanner imports the webhooks

    task = str(db.query_value("SELECT kind FROM scan_log WHERE id = ?", (scan_id,), default="") or "")
    previous = db.query_value("SELECT status FROM scan_log WHERE kind = ? AND id < ? AND finished_at IS NOT NULL"
                              " AND COALESCE(message, '') <> ? ORDER BY id DESC LIMIT 1", (task, scan_id, INTERRUPTED), default="")
    if previous != "error":
        delivery.emit("jellyscope.task.failed", {"task": task, "message": message})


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


def _news_since(last_good_sync: str) -> datetime | None:
    """Where news begins: at the app's previous sync that worked (with an overlap), at most NEWS_LONGEST back - a month
    of downtime is old news. None before the first one: what a newly connected app lists is its past."""
    previous = _moment(last_good_sync)
    return max(previous - NEWS_OVERLAP, datetime.now(UTC) - NEWS_LONGEST) if previous else None


def _fresh(when: Any, since: datetime) -> bool:
    moment = _moment(when)
    return moment is not None and moment >= since


# The messages of the current sync run of each *Arr app (all its pages together); arr_sync() ends the run.
_told: dict[str, int] = {}


# The record of a download that failed, in the history of every *Arr app that downloads.
ARR_FAILED = "downloadFailed"


@_guarded
def arr_history(app: str, rows: list[dict[str, Any]], imported: frozenset[str], files: frozenset[str]) -> None:
    """New records of an *Arr app's history: one message for each download imported (its events `imported`) or failed since
    the last sync that worked - a season pack has a record for every episode. The newest MAX_PER_RUN of a run, the oldest
    of them first (the receiver's last word is the newest); the rest only in the log. `files` = the records of single
    files, for an app whose import of the whole download carries no size."""
    since = _news_since(db.get_setting(f"arr_{app}_last_sync", ""))
    if since is None:
        return
    downloads: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
    for record in rows:
        if record["event_type"] in imported | {ARR_FAILED} and _fresh(record["happened_at"], since):
            key = (record["event_type"], record["download_id"] or record["arr_id"], record["title"])
            downloads.setdefault(key, []).append(record)
    newest = sorted(downloads.values(), key=lambda records: max(str(r["happened_at"]) for r in records), reverse=True)
    room = max(0, MAX_PER_RUN - _told.get(app, 0))
    _told[app] = _told.get(app, 0) + min(room, len(newest))
    if len(newest) > room:
        log.info("webhooks: %s - %s more history records not sent", app, len(newest) - room)
    for records in reversed(newest[:room]):
        first = records[0]
        data = {"app": app, "title": first["title"] or "", "quality": first["quality"] or "",
                "happened_at": delivery.iso(max(str(r["happened_at"]) for r in records))}
        data.update({extra: first[extra] for extra in ("artist", "author") if first.get(extra)})
        episodes = sorted({r["episode"] for r in records if r.get("episode")})
        if episodes:
            data["episode"] = episodes[0] if len(episodes) == 1 else f"{episodes[0]}-{episodes[-1]}"
        if first["event_type"] in imported:
            # Each file once: Sonarr writes one with two episodes twice, each time with the size of the whole.
            size = sum({r.get("file_id") or -r["arr_id"]: r["size_bytes"] or 0 for r in records}.values()) or sum(
                r["size_bytes"] or 0 for r in rows if r["event_type"] in files and r["download_id"]
                and (r["download_id"], r["title"]) == (first["download_id"], first["title"]))
            delivery.emit("arr.download.imported", data | {"size_bytes": size or None})
        else:
            delivery.emit("arr.download.failed", data | {"reason": first["reason"] or ""})


def seerr_state(status: Any, media_status: Any) -> str:
    """The state of a request, as the Seerr page groups it (there "waiting", in a message "pending")."""
    from ..stats import seerr_group     # here: the collector and the syncs load no statistics for it

    group = seerr_group(status, media_status)
    return "pending" if group == "waiting" else group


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
    since = _news_since(services.read_state("seerr_state")["ok_at"])
    new = [c for c in changes if c[1] == "new" and c[0] in rows and since and _fresh(rows[c[0]]["created_at"], since)]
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
    """The end of an *Arr app's sync run; a message when it went from working to failing, or back."""
    _told.pop(app, None)
    if result == "error" and before != "error":
        delivery.emit("arr.sync.failed", {"app": app, "error": str(error) if error else ""})
    elif result == "ok" and before == "error":
        delivery.emit("arr.sync.recovered", {"app": app})
