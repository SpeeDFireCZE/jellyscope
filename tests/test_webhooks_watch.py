"""Webhooks: the watcher of what only a question tells (jellyscope/webhooks/watch.py) - *Arr health, Prowlarr's
indexers, Jellyfin, the collector, the disks and the summary. An event goes once per change; the first look is only
the baseline; a source nobody wants is not asked and its state is forgotten.

Run: .venv/bin/python tests/test_webhooks_watch.py
"""
from __future__ import annotations

import asyncio
import dataclasses
import importlib
import os
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))

_tmp = tempfile.mkdtemp()
os.environ["JELLYFIN_URL"] = "http://jellyfin.example:8096"
os.environ["JELLYFIN_API_KEY"] = "jellyfin-secret-key"
os.environ["JELLYSCOPE_HOME"] = _tmp
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "webhooks-watch.db")
os.environ["SECRET_KEY"] = "test-secret-key"
os.environ["JELLYSCOPE_DEMO"] = "0"

from jellyscope import collector, db, notifications  # noqa: E402
from jellyscope.arr import registry  # noqa: E402
from jellyscope.webhooks import catalog, delivery, store, watch  # noqa: E402

failures = 0


def check(condition: bool, label: str, detail: str = "") -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label} {detail}")
    if not condition:
        failures += 1


db.init_db()
sent: list[tuple[str, dict[str, Any]]] = []
delivery.emit = lambda event, data: sent.append((event, data))


def events(name: str) -> list[dict[str, Any]]:
    return [data for event, data in sent if event == name]


# --- the fakes: Jellyfin, the apps' live state ---------------------------------------------------------------------------
asked = {"jellyfin": 0, "sonarr": 0, "prowlarr": 0}
world: dict[str, Any] = {"jellyfin_up": True, "sonarr": None, "prowlarr": None}


class FakeJellyfin:
    def __init__(self, url: str, key: str, **kwargs: Any) -> None:
        pass

    async def __aenter__(self) -> FakeJellyfin:
        return self

    async def __aexit__(self, *args: Any) -> None:
        return None

    async def system_info(self) -> dict[str, Any]:
        asked["jellyfin"] += 1
        if not world["jellyfin_up"]:
            raise ConnectionError("connection refused by http://jellyfin.example:8096/System/Info?api_key=jellyfin-secret-key")
        return {"Version": "12.1.0"}


def live(app: str):
    async def state() -> dict[str, Any]:
        asked[app] += 1
        return world[app] or {"available": False, "health": None, "indexers": None}
    return state


watch.JellyfinClient = FakeJellyfin
registry.APPS = {**registry.APPS,
                 "sonarr": dataclasses.replace(registry.APPS["sonarr"], live_state=live("sonarr")),
                 "prowlarr": dataclasses.replace(registry.APPS["prowlarr"], live_state=live("prowlarr"))}
registry.connected = lambda: ["sonarr", "prowlarr"]


def health(*messages: str) -> dict[str, Any]:
    # Each check of the app its own source, as Sonarr names them (IndexerStatusCheck, DownloadClientCheck...).
    return {"available": True, "health": [{"type": "warning", "message": m, "source": m.split()[0] + "Check",
                                           "wiki_url": "https://wiki.servarr.com/x"} for m in messages]}


def indexers(*failing: str, off: tuple[str, ...] = (), known: bool = True) -> dict[str, Any]:
    """Prowlarr's state: `off` are switched off by hand, `known` False = its answer about the blocks did not come."""
    names = ["Alpha", "Beta", "Gamma"]
    blocked = {name for name in failing if known and name not in off}
    return {"available": True, "health": [], "unavailable_count": len(blocked) if known else None, "indexers": [
        {"id": n, "name": name, "enabled": name not in off, "blocked_until": "2026-12-18 22:00:00" if name in blocked else None,
         "failing_since": "2026-12-18 21:00:00" if name in blocked else None, "reported": False}
        for n, name in enumerate(names, 1)]}


def look() -> None:
    sent.clear()
    asyncio.run(watch.watch_once())


# --- nobody subscribes: nobody is asked --------------------------------------------------------------------------------------
look()
check(asked == {"jellyfin": 0, "sonarr": 0, "prowlarr": 0} and sent == [], "no webhook: no question, no event",
      repr(asked))

# --- changes() ------------------------------------------------------------------------------------------------------------------
check(watch.changes("trial", {"a": {"n": 1}}) == ([], []), "the first look is only the baseline")
check(watch.changes("trial", {"a": {"n": 1}, "b": {"n": 2}}) == ([{"n": 2}], []), "a new item comes as added")
check(watch.changes("trial", {"b": {"n": 2}}) == ([], [{"n": 1}]), "a gone item comes as gone")
watch.forget("trial")
check(watch.changes("trial", {}) == ([], []), "after forget() the next look is a baseline again")

# --- *Arr health ----------------------------------------------------------------------------------------------------------------
store.save_webhook(None, "Health", "https://flow.example/hook", "", ["arr.health.problem", "arr.health.resolved"], True)
world["sonarr"] = health("Indexers unavailable")
look()
check(sent == [] and asked["sonarr"] == 1 and asked["jellyfin"] == 0, "the first look at a problem going on: nothing")
world["sonarr"] = health("Indexers unavailable", "Download client unavailable")
look()
problem = events("arr.health.problem")
check(len(problem) == 1 and problem[0] == {"app": "sonarr", "type": "warning", "message": "Download client unavailable",
                                           "source": "DownloadCheck", "wiki_url": "https://wiki.servarr.com/x"},
      "a new problem: arr.health.problem", repr(problem))
look()
check(sent == [], "the same problems again: nothing")
world["sonarr"] = health("Download client unavailable")
look()
check([(d["app"], d["message"]) for d in events("arr.health.resolved")] == [("sonarr", "Indexers unavailable")],
      "a problem gone: resolved, with its app")
world["sonarr"] = None
look()
check(sent == [], "Sonarr not answering: no change of its problems")
world["sonarr"] = health("Download client unavailable")
look()
check(sent == [], "Sonarr answers again with the same problem: nothing")
importlib.reload(watch)                 # a new process: only what the database keeps is left
watch.JellyfinClient = FakeJellyfin
look()
check(sent == [], "a restart (the state is in the database): nothing again", repr(sent))

# A check that got worse: IndexerStatusCheck is a warning while some indexers fail and an error when all do. With the
# type in the key the receiver got "problem (error)" and right after it "resolved (warning)" (the audit, A1-09).
def one_check(kind: str) -> dict[str, Any]:
    return {"available": True, "health": [{"type": kind, "source": "IndexerStatusCheck", "wiki_url": "",
                                           "message": f"Indexers unavailable ({kind})"}]}


world["sonarr"] = one_check("warning")
look()
world["sonarr"] = one_check("error")
look()
check([(event, data["type"]) for event, data in sent] == [("arr.health.problem", "error")],
      "a warning that becomes an error: the problem once more, nothing resolved", repr(sent))
world["sonarr"] = health("Download client unavailable")
look()
check([d["type"] for d in events("arr.health.resolved")] == ["error"], "and it resolves once, as it was last",
      repr(events("arr.health.resolved")))

# --- a stale state is forgotten -------------------------------------------------------------------------------------------------
for hook in store.list_webhooks():
    store.delete_webhook(hook["id"])
look()
world["sonarr"] = health()
store.save_webhook(None, "Later", "https://flow.example/hook", "", ["arr.health.resolved"], True)
look()
check(events("arr.health.resolved") == [], "a webhook made later gets no 'resolved' for a problem of the past")

# --- Prowlarr's indexers ----------------------------------------------------------------------------------------------------------
store.save_webhook(None, "Indexers", "https://flow.example/hook", "", ["prowlarr.indexer.down", "prowlarr.indexer.up"], True)
world["prowlarr"] = indexers()
look()
world["prowlarr"] = indexers("Beta")
look()
down = events("prowlarr.indexer.down")
check(down == [{"indexer": "Beta", "since": "2026-12-18T21:00:00Z", "until": "2026-12-18T22:00:00Z"}],
      "an indexer starts failing: prowlarr.indexer.down, its times like every other", repr(down))
# One unanswered question about the blocks (it has 3 seconds) said "works again" and the next pass "fails" (A1-12).
world["prowlarr"] = indexers("Beta", known=False)
look()
check(sent == [], "Prowlarr does not say who is blocked: no change", repr(sent))
world["prowlarr"] = indexers("Beta")
look()
check(sent == [], "and says it again: still none", repr(sent))
world["prowlarr"] = indexers("Beta", off=("Beta",))
look()
check(sent == [], "a failing indexer switched off by hand does not work again", repr(sent))
world["prowlarr"] = indexers("Beta")
look()
check(len(events("prowlarr.indexer.down")) == 1, "switched on and failing again: that is news", repr(sent))
world["prowlarr"] = indexers()
look()
check(events("prowlarr.indexer.up") == [{"indexer": "Beta"}], "it works again: prowlarr.indexer.up", repr(sent))

# --- Jellyfin -----------------------------------------------------------------------------------------------------------------------
store.save_webhook(None, "Jellyfin", "https://flow.example/hook", "", ["jellyfin.unreachable", "jellyfin.recovered"], True)
look()
check(asked["jellyfin"] == 1 and sent == [], "Jellyfin answering at the first look: nothing")
world["jellyfin_up"] = False
look()
first_down = events("jellyfin.unreachable")
look()
check(len(first_down) == 1 and sent == [] and asked["jellyfin"] == 3, "Jellyfin down: one message, the next look none",
      repr(first_down))
world["jellyfin_up"] = True
look()
check(events("jellyfin.recovered") == [{"url_host": "jellyfin.example"}], "Jellyfin back: jellyfin.recovered", repr(sent))
world["jellyfin_up"] = False
look()
down = events("jellyfin.unreachable")
check(len(down) == 1 and down[0]["url_host"] == "jellyfin.example" and "jellyfin-secret-key" not in str(down)
      and "/System/Info" not in str(down), "Jellyfin down: jellyfin.unreachable, without the key or the path", repr(down))
world["jellyfin_up"] = True

# --- the collector, the disk, the summary -----------------------------------------------------------------------------------------
store.save_webhook(None, "Jellyscope", "https://flow.example/hook", "",
                   ["jellyscope.collector.silent", "jellyscope.collector.recovered", "jellyscope.summary"], True)
db.set_setting(collector.LAST_POLL_KEY, datetime.now().strftime(db.TIME_FORMAT))
look()
db.set_setting(collector.LAST_POLL_KEY, "2026-01-01 00:00:00")
look()
silent = events("jellyscope.collector.silent")
check(len(silent) == 1 and "error" in silent[0] and silent[0].get("minutes", 0) > 60, "the collector silent: one message",
      repr(silent))
db.set_setting(collector.LAST_POLL_KEY, datetime.now().strftime(db.TIME_FORMAT))
look()
check(len(events("jellyscope.collector.recovered")) == 1, "and back")

now = datetime.now()
db.set_setting("notify_summary_day", str(now.weekday()))
db.set_setting("notify_summary_time", "00:00")
db.set_setting(notifications.event_key("summary"), "1")
check(notifications.enabled_channels() == [], "(no notification channel is set up)")
asyncio.run(watch.watch_once(now))
summary = [data for event, data in sent if event == "jellyscope.summary"]
check(len(summary) == 1 and {"watched_hours", "plays", "viewers", "top_titles", "top_users"} <= set(summary[0]),
      "the summary at its time, without any notification channel", repr(summary))
sent.clear()
asyncio.run(watch.watch_once(now))
check(not events("jellyscope.summary"), "once a day")
db.set_setting(notifications.event_key("summary"), "0")
db.set_setting("webhook_summary_sent", "")
asyncio.run(watch.watch_once(now))
check(not events("jellyscope.summary"), "a switched-off summary sends nothing")

check(set(watch.SOURCES) == set(catalog.POLLED), "the watcher knows every source of the catalog")

# --- the disks ----------------------------------------------------------------------------------------------------------------
# One key for all disks: while Archive was under the limit, Movies running out in 3 days told nobody (A1-13).
store.save_webhook(None, "Disks", "https://flow.example/hook", "", ["jellyscope.disk.running_out"], True)
low: list[dict[str, Any]] = []
real_low = getattr(notifications, "disks_running_out", None)
notifications.disks_running_out = lambda told=None: list(low)
archive = {"key": "dev-a", "disk": "Archive", "days": 9, "free_bytes": 10**9}
movies = {"key": "dev-m", "disk": "Movies", "days": 3, "free_bytes": 10**10}
look()
low[:] = [archive]
look()
check(events("jellyscope.disk.running_out") == [{"disk": "Archive", "days": 9, "free_bytes": 10**9}],
      "a disk under the limit: jellyscope.disk.running_out", repr(sent))
low[:] = [movies, {**archive, "days": 8}]
look()
check([d["disk"] for d in events("jellyscope.disk.running_out")] == ["Movies"], "another one: its own message", repr(sent))
low[:] = [{**archive, "days": 8}]
look()
low[:] = [movies, archive]
look()
check([d["disk"] for d in events("jellyscope.disk.running_out")] == ["Movies"], "freed and filling again: told again",
      repr(sent))
notifications.disks_running_out = real_low

# --- the review's findings M5, M15, M16, M17 ---------------------------------------------------------------------------------
import json  # noqa: E402
from datetime import UTC, timedelta  # noqa: E402

from jellyscope import i18n  # noqa: E402

writes: list[str] = []
real_set = db.set_setting


def counting_set(key: str, value: str) -> None:
    writes.append(key)
    real_set(key, value)


db.set_setting = counting_set
watch.changes("steady", {"a": {"n": 1}})
writes.clear()
watch.changes("steady", {"a": {"n": 2}})
watch.changes("steady", {"a": {"n": 3}})
check(writes == [], "the same keys again (other values): the state is not written on every pass", repr(writes))
watch.changes("steady", {"a": {"n": 3}, "b": {}})
check(writes == [watch._key("steady")], "a change of the keys is written")
db.set_setting = real_set
check(all(any(key.startswith(p) for p in db.UNLOGGED_SETTINGS)
          for key in ("webhook_state_collector", "webhook_summary_sent", "webhook_state_update")),
      "the watcher's records are not written into the settings log")

# Down, announced, and then the server was off for a night: the receiver still thinks Jellyfin is down. A state older
# than half an hour counted as a first look, so "recovered" never came - and what broke meanwhile was never told (A1-03).
world["jellyfin_up"] = False
look()
check(len(events("jellyfin.unreachable")) == 1, "(Jellyfin goes down)")
real_utcnow, real_datetime = db.utcnow, watch.__dict__.get("datetime")


class Tomorrow(datetime):
    @classmethod
    def now(cls, tz: Any = None) -> datetime:
        return super().now(tz) + timedelta(hours=14)


watch.datetime = Tomorrow
world["jellyfin_up"] = True
look()
check(events("jellyfin.recovered") == [{"url_host": "jellyfin.example"}], "14 hours without a look: still recovered",
      repr(sent))
watch.datetime = real_datetime
stored = json.dumps({"at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"), "items": {"IndexerStatusCheck|warning": {"n": 1}}})
db.set_setting(watch._key("arr_health_sonarr"), stored)
look()
check(events("arr.health.problem") == [] and events("arr.health.resolved") == [],
      "a state written by 1.10.2 (other keys) is only a baseline: the update tells nothing twice", repr(sent))

store.save_webhook(None, "Health 2", "https://flow.example/hook", "", ["arr.health.problem", "arr.health.resolved"], True)
world["sonarr"] = {"available": True, "health": [{"type": "warning", "source": "IndexerStatusCheck", "wiki_url": "",
                                                  "message": "Indexers unavailable due to failures: A"}]}
look()
world["sonarr"] = {"available": True, "health": [{"type": "warning", "source": "IndexerStatusCheck", "wiki_url": "",
                                                  "message": "Indexers unavailable due to failures: A, B"}]}
look()
check(sent == [], "the list in a health message changes, the problem is the same: nothing", repr(sent))

db.set_setting("ui_language", "cs")
collector.store_error(i18n.Message("Unexpected error: {error}", error="boom"))
db.set_setting(collector.LAST_POLL_KEY, "2026-01-01 00:00:00")
watch.forget("collector")
look()
db.set_setting(collector.LAST_POLL_KEY, datetime.now().strftime(db.TIME_FORMAT))
look()
db.set_setting(collector.LAST_POLL_KEY, "2026-01-01 00:00:00")
look()
silent = events("jellyscope.collector.silent")
check(silent and silent[0]["error"] == "Unexpected error: boom", "the collector's error goes in English, as the rest",
      repr(silent))
db.set_setting("ui_language", "en")

print(f"\nDONE - failures: {failures}")
sys.exit(1 if failures else 0)
