"""The watcher of what only a question tells: the *Arr apps' health, Prowlarr's indexers, whether Jellyfin answers,
the collector, the disks and the summary. Every 5 minutes, and only the sources a switched-on webhook wants - without
webhooks it asks nothing.

What was seen last is kept in the settings (`webhook_state_<source>`, JSON), so a restart sends nothing again. The
first look at a source is only the baseline: a new webhook does not get everything that is going on right now. A
source nobody wants has its state forgotten - a webhook made a month later would otherwise get "resolved" for a
problem of the past.
"""
from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from .. import db, notifications
from ..arr import registry
from ..jellyfin import JellyfinClient
from . import delivery, store
from .catalog import POLLED

log = logging.getLogger(__name__)

WATCH_SECONDS = 300
START_DELAY_SECONDS = 30          # let the application start
JELLYFIN_TIMEOUT = 10
STATE_PREFIX = "webhook_state_"
SUMMARY_SENT_KEY = "webhook_summary_sent"
STALE = timedelta(minutes=30)     # a state not looked at for longer (Jellyscope was down) is only a baseline again
REFRESH = timedelta(minutes=15)   # an unchanged state is written again only this often (its time stays fresh)
TIME = "%Y-%m-%dT%H:%M:%SZ"


def _key(source: str) -> str:
    return STATE_PREFIX + source


def _stored(source: str, now: datetime) -> tuple[dict[str, Any] | None, datetime | None]:
    """The stored items and when they were looked at; (None, None) when there are none or they are too old to compare
    with (Jellyscope did not run for a while - what changed meanwhile is no news)."""
    try:
        stored = json.loads(db.get_setting(_key(source), "") or "null")
        at = datetime.strptime(stored["at"], TIME).replace(tzinfo=UTC)
    except (ValueError, TypeError, KeyError):
        return None, None
    if now - at > STALE or not isinstance(stored.get("items"), dict):
        return None, None
    return stored["items"], at


def changes(source: str, now_items: dict[str, dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(added, gone) against the stored state of the source, by their keys. Without a usable stored state it only
    stores this one and returns nothing - the first look is the baseline. Written only when the keys change or the
    time needs refreshing, not on every pass (the values of an item may vary - minutes, a list in a message)."""
    now = datetime.now(UTC)
    stored, at = _stored(source, now)
    if stored is None or at is None or set(stored) != set(now_items) or now - at > REFRESH:
        db.set_setting(_key(source), json.dumps({"at": now.strftime(TIME), "items": now_items}, ensure_ascii=False,
                                                sort_keys=True, default=str))
    if stored is None:
        return [], []
    return ([item for key, item in now_items.items() if key not in stored],
            [item for key, item in stored.items() if key not in now_items])


def forget(source: str) -> None:
    if db.get_setting(_key(source), ""):
        db.set_setting(_key(source), "")


# --- the sources ----------------------------------------------------------------------------------------------------------

async def _jellyfin(now: datetime) -> None:
    url, key = db.jellyfin_connection()
    if not url:
        return
    host = store.host_of(url)
    items: dict[str, dict[str, Any]] = {}
    try:
        async with JellyfinClient(url, key) as client:
            await asyncio.wait_for(client.system_info(), JELLYFIN_TIMEOUT)
    except Exception as error:  # noqa: BLE001 - any failure to answer is "does not answer"
        # The error without the address's path and the key (Jellyfin's errors may carry the request).
        detail = str(error)
        if (key and key in detail) or url in detail:
            detail = host
        items["down"] = {"url_host": host, "error": f"{type(error).__name__}: {detail}"[:300]}
    added, gone = await asyncio.to_thread(changes, "jellyfin", items)
    for item in added:
        delivery.emit("jellyfin.unreachable", item)
    for _ in gone:
        delivery.emit("jellyfin.recovered", {"url_host": host})


def _health_items(app: str, health: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    items = {}
    for problem in health:
        # Bazarr says what and what is wrong, the others a message.
        message = str(problem.get("message") or "") or ": ".join(
            str(problem.get(part) or "") for part in ("what", "problem") if problem.get(part))
        kind, source = str(problem.get("type") or ""), str(problem.get("source") or "")
        # By the check, not the sentence: Sonarr's message lists the indexers, and a change of the list is no new
        # problem. Bazarr names no check: its sentence is the key.
        items[f"{source}|{kind}" if source else f"{kind}|{message}"] = {"app": app, "type": kind, "message": message,
                                     "source": source,
                                     "wiki_url": str(problem.get("wiki_url") or "")}
    return items


async def _arr_health(now: datetime) -> None:
    connected = registry.connected()
    for key, app in registry.APPS.items():
        if key not in connected or app.live_state is None:
            await asyncio.to_thread(forget, f"arr_health_{key}")
            continue
        state = await app.live_state()
        if not state.get("available") or state.get("health") is None:
            continue                    # the app does not answer now: nothing is known about its problems
        added, gone = await asyncio.to_thread(changes, f"arr_health_{key}", _health_items(key, state["health"]))
        for item in added:
            delivery.emit("arr.health.problem", item)
        for item in gone:
            delivery.emit("arr.health.resolved", item)


async def _indexers(now: datetime) -> None:
    app = registry.APPS.get("prowlarr")
    if app is None or app.live_state is None or "prowlarr" not in registry.connected():
        await asyncio.to_thread(forget, "indexers")
        return
    state = await app.live_state()
    if not state.get("available") or state.get("indexers") is None:
        return
    items = {str(row["id"]): {"indexer": row["name"], "since": row.get("failing_since"), "until": row.get("blocked_until")}
             for row in state["indexers"] if row.get("enabled") and (row.get("blocked_until") or row.get("reported"))}
    added, gone = await asyncio.to_thread(changes, "indexers", items)
    for item in added:
        delivery.emit("prowlarr.indexer.down", item)
    for item in gone:
        delivery.emit("prowlarr.indexer.up", {"indexer": item["indexer"]})


def _collector_error() -> str:
    """The collector's stored error in English, as every other text of a webhook (the notification has it in the
    server's language)."""
    from .. import collector

    return collector.error_text("en").strip() if db.get_setting(collector.STATUS_KEY, "") == "error" else ""


async def _collector(now: datetime) -> None:
    state = await asyncio.to_thread(notifications.collector_state)
    items: dict[str, dict[str, Any]] = {}
    if state["bad"]:
        values = state["values"]
        minutes = int(values["minutes"]) if str(values["minutes"]).isdigit() else 0
        since = (datetime.now(UTC) - timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")
        items["silent"] = {"since": since, "minutes": minutes, "error": await asyncio.to_thread(_collector_error)}
    added, gone = await asyncio.to_thread(changes, "collector", items)
    for item in added:
        delivery.emit("jellyscope.collector.silent", item)
    for _ in gone:
        delivery.emit("jellyscope.collector.recovered", {})


async def _disk(now: datetime) -> None:
    state = await asyncio.to_thread(notifications.space_state)
    failing, _reason = notifications.space_running_out(state)
    items: dict[str, dict[str, Any]] = {}
    if failing:
        growth = state["growth"]
        items["low"] = {"disk": state["values"]["disk"], "days": int(growth.get("days_left") or 0),
                        "free_bytes": growth.get("free_space")}
    added, _gone = await asyncio.to_thread(changes, "disk", items)
    for item in added:
        delivery.emit("jellyscope.disk.running_out", item)


async def _summary(now: datetime) -> None:
    if not notifications.event_enabled("summary") or not notifications.summary_due(now, SUMMARY_SENT_KEY):
        return
    values = await asyncio.to_thread(notifications.summary_values)
    delivery.emit("jellyscope.summary", values)
    db.set_setting(SUMMARY_SENT_KEY, now.date().isoformat())


SOURCES: dict[str, Callable[[datetime], Awaitable[None]]] = {
    "jellyfin": _jellyfin, "arr_health": _arr_health, "indexers": _indexers,
    "collector": _collector, "disk": _disk, "summary": _summary,
}


def _forget_source(source: str) -> None:
    if source == "arr_health":
        for key in registry.APPS:
            forget(f"arr_health_{key}")
    else:
        forget(source)


async def watch_once(now: datetime | None = None) -> None:
    """One look at every wanted source. `now` (local time, as the summary's schedule) for the tests."""
    moment = now or datetime.now()
    for source, look in SOURCES.items():
        try:
            if not store.any_subscriber(POLLED[source]):
                await asyncio.to_thread(_forget_source, source)
                continue
            await look(moment)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - one source must not stop the others
            log.exception("webhooks: watching %s failed", source)


async def watch_forever() -> None:
    """The loop for the whole time the application runs (web/start.py). It never falls."""
    await asyncio.sleep(START_DELAY_SECONDS)
    while True:
        await watch_once()
        await asyncio.sleep(WATCH_SECONDS)
