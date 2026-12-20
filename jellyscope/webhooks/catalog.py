"""The events a webhook can subscribe to (spec docs/superpowers/specs/2026-12-18-webhooks-design.md).

A key names what happened, from the widest to the narrowest: `arr.health.problem`. The receiver (Flowyard, say)
filters by it, Jellyscope only tells the facts. The labels and the headings of the areas are English translation
keys - the settings form shows them in the reader's language.
"""
from __future__ import annotations

# The areas of the form, in the order of the spec, and their events.
AREAS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Jellyscope", ("jellyscope.collector.silent", "jellyscope.collector.recovered", "jellyscope.disk.running_out",
                    "jellyscope.summary", "jellyscope.task.failed", "jellyscope.update.available",
                    "jellyscope.signin.blocked")),
    ("Jellyfin", ("jellyfin.unreachable", "jellyfin.recovered", "playback.started", "playback.stopped",
                  "library.added")),
    ("*Arr", ("arr.health.problem", "arr.health.resolved", "arr.sync.failed", "arr.sync.recovered",
              "arr.download.failed", "arr.download.imported")),
    ("Prowlarr", ("prowlarr.indexer.down", "prowlarr.indexer.up")),
    ("Seerr", ("seerr.request.new", "seerr.request.status")),
)

EVENTS: tuple[str, ...] = tuple(event for _, events in AREAS for event in events)

# Sent by the Test button only: nobody subscribes to it, it goes to the tested webhook whatever it chose.
TEST_EVENT = "jellyscope.test"

LABELS: dict[str, str] = {
    "jellyscope.collector.silent": "The collector stopped collecting",
    "jellyscope.collector.recovered": "The collector collects again",
    "jellyscope.disk.running_out": "A disk is running out of space",
    "jellyscope.summary": "The regular summary",
    "jellyscope.task.failed": "A task failed",
    "jellyscope.update.available": "A new version of Jellyscope",
    "jellyscope.signin.blocked": "Signing in was blocked",
    "jellyfin.unreachable": "Jellyfin does not answer",
    "jellyfin.recovered": "Jellyfin answers again",
    "playback.started": "A playback started",
    "playback.stopped": "A playback ended",
    "library.added": "New titles in the library",
    "arr.health.problem": "An app reports a new health problem",
    "arr.health.resolved": "A health problem went away",
    "arr.sync.failed": "Syncing an app failed",
    "arr.sync.recovered": "Syncing an app works again",
    "arr.download.failed": "A download failed",
    "arr.download.imported": "A download was imported",
    "prowlarr.indexer.down": "An indexer fails",
    "prowlarr.indexer.up": "An indexer works again",
    "seerr.request.new": "A new request",
    "seerr.request.status": "A request changed its state",
}

# What only a question tells (webhooks/watch.py): the source the watcher asks and the events it may send. A source
# nobody subscribes to is not asked at all.
POLLED: dict[str, frozenset[str]] = {
    "jellyfin": frozenset({"jellyfin.unreachable", "jellyfin.recovered"}),
    "arr_health": frozenset({"arr.health.problem", "arr.health.resolved"}),
    "indexers": frozenset({"prowlarr.indexer.down", "prowlarr.indexer.up"}),
    "collector": frozenset({"jellyscope.collector.silent", "jellyscope.collector.recovered"}),
    "disk": frozenset({"jellyscope.disk.running_out"}),
    "summary": frozenset({"jellyscope.summary"}),
}
