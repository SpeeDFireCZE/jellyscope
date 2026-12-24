"""The apps of the *Arr page in one place.

The *Arr page has a tab for every connected app, Settings → *Arr a card for every app, and the task
"*Arr sync" syncs them all. The web and the task name none of them, they ask this registry. Another app
is only added here - with functions that do the same for it: save the settings, test the connection,
sync, tell the state, delete the downloaded data, give the cards.

Every app is an `App`: a few facts and functions without the app argument (it is filled in already).
The order in the dict `APPS` is the order of the tabs and of the cards in Settings.

The functions are looked up only when called (`_later`), not on import: tests substitute the apps'
package functions (`_package.substitute`) and a reference stored on import would point at the
original.

The registry is the only place that knows every app. Hence a module of its own that the door of the
package `arr` does not import: whoever takes one app (`from jellyscope.arr import bazarr`) does not
load the others with it.
"""
from __future__ import annotations

import asyncio
import importlib
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import httpx

from .. import cards_bazarr, cards_lidarr, cards_prowlarr, cards_radarr, cards_readarr, cards_sonarr
from ..cards_base import Card
from ..services import SYNC_ALREADY_RUNNING as ALREADY_RUNNING
from ..services import ServiceError, is_connected
from . import bazarr, lidarr, prowlarr, radarr, readarr, sonarr

log = logging.getLogger("jellyscope.arr")

# What the deletion dialog says of Sonarr, Radarr, Lidarr and Readarr (App.delete_note, a translation key).
HISTORY_GOES_WITH_TITLES = ("An app deletes the history of a title together with the title. Records of titles it no longer has, "
                            "or from before it was installed anew, will not come back after deleting.")


@dataclass(frozen=True)
class App:
    """One app of the *Arr page: what the web and the task need to know about it and to be able to do."""

    key: str                                                # part of the address and of the settings keys: "sonarr"
    name: str                                               # "Sonarr" (not translated)
    stored_settings: Callable[[], dict[str, Any]]           # {"enabled", "url", "has_key"}
    save_settings: Callable[[bool, str, str], str]          # (enabled, address, key) -> an error, or ""
    check_connection: Callable[[str, str], Awaitable[tuple[bool, str]]]  # (address, key) -> (ok, the version or an error)
    synchronize: Callable[[], Awaitable[dict[str, Any]]]    # {"new_count": n, …}; an error = ServiceError
    sync_running: Callable[[], bool]                        # is a sync running right now?
    sync_state: Callable[[], dict[str, Any]]                # the state of the last sync
    event_count: Callable[[], int]                          # how many downloaded records are in the database
    delete_downloaded_data: Callable[[], Awaitable[int]]    # deletes the downloaded data, returns the count
    cards: Callable[[], tuple[Card, ...]]                   # the app's cards from the registry
    card_key: Callable[[str], str]                          # a card's name -> its key in the card registry
    sections: tuple[tuple[str, tuple[str, ...]], ...]       # the headings of the page's sections and their cards' names
    template: str                                           # the template of the app's page
    period: Callable[[Any], Any]                            # the cards' period ("the whole history" of the app)
    sample_url: str                                         # the hint in the address field
    key_hint: str                                           # where to find the key in the app (a translation key)
    # What else to say in the dialog "Delete downloaded data" (delete downloaded data; a translation key); empty = nothing.
    delete_note: str = ""
    # Only apps that download (the card "Downloading"); the others do not have them and the web answers 404.
    # The provisional poster of a title being downloaded: (title id) -> (content, image type), or None.
    provisional_poster: Callable[[int], Awaitable[tuple[bytes, str] | None]] | None = None
    # The live state (queue, calendar, health; 3 s, a minute's memory) - the API reads it (api_arr).
    live_state: Callable[[], Awaitable[dict[str, Any]]] | None = None
    # The API's statistics of the app (arr/<app>/api_data.py): (days, the live state) -> the answer of /stats;
    # Prowlarr also every indexer's availability (/indexers).
    api_stats: Callable[[int, dict[str, Any]], dict[str, Any]] | None = None
    api_indexers: Callable[[int, dict[str, Any]], dict[str, Any]] | None = None
    # The data of the slice of the card "Downloading" for an admin (True) or the others (False), with `refresh`.
    downloading: Callable[[bool], Awaitable[dict[str, Any]]] | None = None
    downloading_template: str = ""                          # the template of that slice
    # The name of the app that really answers when it can differ from `name` (Readarr, Chaptarr or Bookshelf).
    detected_name: Callable[[], str] | None = None
    # The slow counts of the live card (missing, cutoff; Bazarr's missing subtitles), counted by the *Arr sync task
    # after the history - not by "Sync now" in Settings, which waits for its result (23. 11. 2026). Prowlarr has no
    # counts: in their place it takes a sample of the indexers' status (their availability over time).
    refresh_counts: Callable[[], Awaitable[None]] | None = None
    # Prowlarr only: measuring the indexers' status in the background (arr/prowlarr/watch.py). Its switch and interval
    # in the app's form in Settings - {"enabled", "interval", "minimum", "maximum"}, and saving them (a cleared interval
    # keeps the stored one) - and the marker of a stored change: the app's cards are redrawn when it moves
    # (web/base.change_markers).
    watch_settings: Callable[[], dict[str, Any]] | None = None
    save_watch_settings: Callable[[bool, str], None] | None = None
    marker: Callable[[], str] | None = None
    # The demo only: a function that gives the app's made-up handler (its package's demo.py, imported only when asked
    # - see _demo). demo_apps.load_fakes registers it in demo_switch under `name`. None = the demo leaves the app out.
    demo: Callable[[], Callable[[httpx.Request], httpx.Response]] | None = None

    def shown_name(self) -> str:
        """The name people see - in the *Arr menu, on the tab and in Settings: the app that answers, else `name`
        (the user, 23. 11. 2026: "Readarr = readarr, Chaptarr = chaptarr")."""
        return (self.detected_name() if self.detected_name else "") or self.name


def _later(package: Any, name: str) -> Callable[..., Any]:
    """A package function looked up only when called."""
    def call(*args: Any, **kwargs: Any) -> Any:
        return getattr(package, name)(*args, **kwargs)
    return call


def _demo(package: Any) -> Callable[[], Callable[[httpx.Request], httpx.Response]]:
    """The app's made-up handler for the demo: `handler` of its package's `demo.py` (`arr/<app>/demo.py`).

    The module is imported only when the function is called (demo_apps.load_fakes, in the demo mode only), so a
    real installation never loads it.
    """
    def handler() -> Callable[[httpx.Request], httpx.Response]:
        return importlib.import_module(f"{package.__name__}.demo").handler
    return handler


def _slice_data(package: Any, cards: Any) -> Callable[[bool], Awaitable[dict[str, Any]]]:
    """The data of one app's slice of the card "Downloading": the queue's state (the package) and the template's data from it (the cards)."""
    async def data(admin: bool) -> dict[str, Any]:
        state = await package.download_state()
        # Looking up titles in the library is a database query - in a thread, so the web runs meanwhile.
        return await asyncio.to_thread(cards.downloading, state, admin)
    return data


def _app(key: str, package: Any, cards: Any, **own: Any) -> App:
    """An app from its package and its cards. What every app has goes under one name in all of them; `own` is what
    this app has differently, or as the only one."""
    in_package = ("stored_settings", "save_settings", "check_connection", "synchronize", "refresh_counts", "sync_running", "sync_state",
                  "live_state", "api_stats", "event_count", "delete_downloaded_data")
    shared = dict(
        key=key, name=package.NAME, template=f"arr_{key}.html", demo=_demo(package),
        cards=lambda: cards.CARDS, card_key=cards.card_key, sections=cards.SECTIONS,
        key_hint="In the app: Settings → General → Security → API Key.",
        **{name: _later(package, name) for name in in_package})
    return App(**shared | own)


def _downloading_app(key: str, package: Any, cards: Any, **own: Any) -> App:
    """An app that downloads: besides the rest it has the card "Downloading" and the provisional posters."""
    return _app(key, package, cards, delete_note=HISTORY_GOES_WITH_TITLES,
                provisional_poster=_later(package, "provisional_poster"), downloading=_slice_data(package, cards), **own)


APPS: dict[str, App] = {app.key: app for app in (
    _downloading_app("sonarr", sonarr, cards_sonarr, period=cards_sonarr.sonarr_period, sample_url="http://localhost:8989",
                     downloading_template="_sonarr_downloading_body.html"),
    _downloading_app("radarr", radarr, cards_radarr, period=cards_radarr.radarr_period, sample_url="http://localhost:7878",
                     downloading_template="_radarr_downloading_body.html"),
    # Music, the unit is the album.
    _downloading_app("lidarr", lidarr, cards_lidarr, period=cards_lidarr.lidarr_period, sample_url="http://localhost:8686",
                     downloading_template="_lidarr_downloading_body.html"),
    # Books, the unit is the book; Readarr or one of its forks (Chaptarr, Bookshelf).
    _downloading_app("readarr", readarr, cards_readarr, period=cards_readarr.readarr_period, sample_url="http://localhost:8787",
                     downloading_template="_readarr_downloading_body.html", detected_name=_later(readarr, "app_name")),
    _app("bazarr", bazarr, cards_bazarr, period=cards_bazarr.bazarr_period, sample_url="http://localhost:6767",
         key_hint="In Bazarr: Settings → General → Security → API Key."),
    # Unlike the others Prowlarr keeps its history only for a limited time: after the downloaded data is deleted, only
    # what it still has comes back from it, and the samples of the indexers' availability (stored by its package) not at all.
    _app("prowlarr", prowlarr, cards_prowlarr, period=cards_prowlarr.prowlarr_period, sample_url="http://localhost:9696",
         delete_note=("Prowlarr keeps its history only for a limited time (30 days by default). "
                      "Anything older will not come back after deleting. "
                      "The samples of the indexers' availability are deleted too and cannot be fetched again."),
         refresh_counts=_later(prowlarr, "take_sample"), api_indexers=_later(prowlarr, "api_indexers"),
         watch_settings=_later(prowlarr, "watch_settings"), save_watch_settings=_later(prowlarr, "save_watch_settings"),
         marker=_later(prowlarr, "status_marker")),
)}


def connected() -> list[str]:
    """The keys of the switched-on apps with both an address and a key, in the registry's order."""
    return [key for key, app in APPS.items() if is_connected(app.stored_settings())]


async def synchronize_all() -> dict[str, dict[str, Any]]:
    """Sync every connected app. An error of one does not stop the others.

    Returns {key: {"new_count", …}}, {key: {"error": the error}} (a ServiceError, kept as a key and values for
    the task log; another failure as its text), or {key: {"running": True}} when a
    sync of the same app is already running (the button in Settings and the task met - that is no
    error).
    """
    results: dict[str, dict[str, Any]] = {}
    for key in connected():
        app = APPS[key]
        try:
            results[key] = await app.synchronize()
        except ServiceError as error:
            if error.template == ALREADY_RUNNING:      # no error: the button in Settings and the task met
                results[key] = {"running": True}
                continue
            log.warning("%s sync failed: %s", app.name, error)
            results[key] = {"error": error}
        except Exception as error:   # noqa: BLE001 - one app must not bring the others down
            log.warning("%s sync failed: %s", app.name, error)
            results[key] = {"error": str(error)}
        else:
            await _refresh_counts(app)
    return results


async def _refresh_counts(app: App) -> None:
    """The app's slow counts after its history. A failure is no failure of the sync: the counts wait for the next
    run (a count that does not come keeps its last value anyway, services.count_wanted)."""
    if app.refresh_counts is None:
        return
    try:
        await app.refresh_counts()
    except Exception as error:   # noqa: BLE001 - the history is in; the counts wait for the next run
        log.warning("%s: the counts were not updated: %s", app.name, error)
