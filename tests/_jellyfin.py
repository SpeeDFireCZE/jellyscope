"""A made-up Jellyfin behind the application's REAL client, for the tests of the syncs, the collector and the imports.

`Jellyfin().install()` answers every JellyfinClient of the application through its own code (paging, retries, odd answers
are the client's own): libraries with their items, `ParentId`, `Ids`, types, sorting, `MinDateLastSaved`. `before` sees
every request first and may answer it - an empty page, a file deleted in the middle of the reading.

`film()`, `episode()` are items as Jellyfin 12.1 sends them (an episode has no TMDB id: Jellyfin's provider gives it only
TVDB and IMDB ids - an NFO file of a media manager gives it one of its own, `ProviderIds={"Tmdb": ...}`), `play()` writes one
play, `rows()` reads.

The file starts with an underscore, so the suite does not run it as a test. Import it only after the environment is set.
"""
from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

import httpx

from _package import substitute
from jellyscope import db, demo_switch

Item = dict[str, Any]
SORTING: dict[str, Callable[[Item], Any]] = {
    "SortName": lambda item: (item.get("Name") or "", item["Id"]),
    "DateCreated": lambda item: (item.get("DateCreated") or "", item["Id"]),
}


class Jellyfin:
    """The server: `libraries` is {id: {"Name", "CollectionType", "items"}}, `requests` everything it was asked."""

    def __init__(self) -> None:
        self.libraries: dict[str, dict[str, Any]] = {}
        self.users: list[Item] = [{"Id": "u1", "Name": "Jana", "Policy": {"IsAdministrator": True, "IsDisabled": False}}]
        self.sessions: list[Item] = []
        self.storage: Item | None = None                # None = an older server, 404
        self.requests: list[httpx.Request] = []
        self.before: Callable[[httpx.Request], httpx.Response | None] | None = None

    def install(self) -> Jellyfin:
        # Every client asks demo_switch for its transport (demo_switch.transport), None = the network.
        substitute(demo_switch, "transport", lambda name: httpx.MockTransport(self.handle))
        return self

    def library(self, library_id: str, name: str, kind: str, items: list[Item]) -> None:
        self.libraries[library_id] = {"Name": name, "CollectionType": kind, "items": list(items)}

    def put(self, library_id: str, *items: Item) -> None:
        self.libraries[library_id]["items"].extend(items)

    def drop(self, library_id: str, *ids: str) -> None:
        self.libraries[library_id]["items"] = [item for item in self.libraries[library_id]["items"] if item["Id"] not in ids]

    def asked_about(self, item_id: str) -> int:
        """How many requests named this id."""
        return sum(item_id in str(request.url) for request in self.requests)

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        answer = self.before(request) if self.before else None
        if answer is not None:
            return answer
        path = request.url.path
        if path == "/Items":
            return httpx.Response(200, json=self._items(dict(request.url.params)))
        plain: dict[str, Any] = {
            "/System/Info": {"Version": "12.1.0", "Id": "server", "ServerName": "test"}, "/Users": self.users, "/Sessions": self.sessions,
            "/Library/VirtualFolders": [{"Name": v["Name"], "ItemId": k, "CollectionType": v["CollectionType"], "Locations": [f"/media/{v['Name']}"]}
                                        for k, v in self.libraries.items()],
            "/System/Info/Storage": self.storage}
        return httpx.Response(200, json=plain[path]) if plain.get(path) is not None else httpx.Response(404, text="not found")

    def _items(self, asked: dict[str, str]) -> Item:
        everything = [item for library in self.libraries.values() for item in library["items"]]
        if "Ids" in asked:
            wanted = set(asked["Ids"].split(","))
            found = [item for item in everything if item["Id"] in wanted]
            return {"Items": found, "TotalRecordCount": len(found), "StartIndex": 0}
        if "ParentId" in asked:
            everything = self.libraries.get(asked["ParentId"], {"items": []})["items"]
        types = set((asked.get("IncludeItemTypes") or "").split(",")) - {""}
        since = asked.get("MinDateLastSaved", "")[:19]
        found = [item for item in everything if (not types or item.get("Type") in types)
                 and (not since or str(item.get("_saved") or item.get("DateCreated") or "")[:19] >= since)]
        found.sort(key=SORTING[(asked.get("SortBy") or "SortName").split(",")[0]], reverse=asked.get("SortOrder") == "Descending")
        start, limit = int(asked.get("StartIndex") or 0), int(asked.get("Limit") or 10 ** 9)
        return {"Items": found[start:start + limit], "TotalRecordCount": len(found), "StartIndex": start}


def film(item_id: str, name: str, tmdb: str = "", year: int | None = 2021, added: str = "2025-01-01T00:00:00.0000000Z", path: str = "",
         size: int = 5_000_000_000, codec: str = "hevc", **more: Any) -> Item:
    path = path or f"/media/{item_id}.mkv"
    return {"Id": item_id, "Name": name, "Type": "Movie", "ProductionYear": year, "RunTimeTicks": 60_000_000_000, "DateCreated": added,
            "ProviderIds": {"Tmdb": tmdb} if tmdb else {}, "Path": path, "IsFolder": False,
            "MediaSources": [{"Id": item_id, "Path": path, "Size": size, "Container": "mkv", "RunTimeTicks": 60_000_000_000, "Bitrate": 8_000_000,
                              "MediaStreams": [{"Type": "Video", "Index": 0, "Codec": codec, "Width": 1920, "Height": 1080, "VideoRange": "SDR", "VideoRangeType": "SDR"},
                                               {"Type": "Audio", "Index": 1, "Codec": "ac3", "Language": "cze", "Channels": 6, "IsDefault": True}]}], **more}


def episode(item_id: str, series_id: str, series: str, season: int, number: int, name: str = "", **more: Any) -> Item:
    return {**film(item_id, name or f"Episode {number}"), "Type": "Episode", "SeriesId": series_id, "SeriesName": series,
            "ParentIndexNumber": season, "IndexNumber": number, "ProviderIds": {"Tvdb": f"70{season}{number}"}, **more}


def play(item_id: str, name: str = "", kind: str | None = "Movie", started: str = "2026-01-01 10:00:00", seconds: int = 3600,
         user: str = "u1", key: str = "", library: str | None = None, series: str | None = None, device: str = "TV") -> int:
    """One closed play; `key` starting with "import:" makes it one an import brought."""
    end = (datetime.strptime(started, db.TIME_FORMAT) + timedelta(seconds=seconds)).strftime(db.TIME_FORMAT)
    with db.connect() as conn:
        return conn.insert_returning_id(
            "INSERT INTO playback (session_key, user_id, user_name, item_id, item_name, item_type, series_name, library_id, device_name, started_at,"
            " last_seen_at, ended_at, watched_seconds, is_active) VALUES (?,?,'Jana',?,?,?,?,?,?,?,?,?,?,0)",
            (key or f"s{started}::{item_id}", user, item_id, name or item_id, kind, series, library, device, started, end, end, seconds))


def rows(sql: str, params: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
    return [tuple(row.values()) for row in db.query_all(sql, params)]


def plays() -> dict[str, int]:
    """{item id: how many plays it has}."""
    return {str(item): count for item, count in rows("SELECT item_id, COUNT(*) FROM playback GROUP BY item_id")}
