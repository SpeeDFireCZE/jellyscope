"""An episode without genres of its own takes its series' genres (jellyscope/scanner/from_series.py).

Jellyfin keeps a series' genres on the series - an item the library does not store (a wrapper) - and most of its
episodes have none. Without this the genres of series were nearly empty everywhere (the viewer's genres, the genre
cards, the Year in review).

Run: .venv/bin/python tests/test_series_genres.py
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))
sys.path.insert(0, str(PROJECT / "tests"))

_tmp = tempfile.mkdtemp()
os.environ["JELLYFIN_URL"] = "http://127.0.0.1:1"
os.environ["JELLYFIN_API_KEY"] = "test-key"
os.environ["JELLYSCOPE_HOME"] = _tmp
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "series-genres.db")
os.environ["SECRET_KEY"] = "test-secret-key"
os.environ["JELLYSCOPE_DEMO"] = "0"

from _package import substitute  # noqa: E402
from jellyscope import db, scanner  # noqa: E402
from jellyscope.jellyfin import JellyfinClient  # noqa: E402

failures = 0


def check(condition: bool, label: str, detail: str = "") -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label} {detail}")
    if not condition:
        failures += 1


def ago(minutes: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%S.0000000Z")


db.init_db()

SERIES = {"s1": {"Id": "s1", "Name": "Severance", "Type": "Series", "Genres": ["Drama", "Sci-Fi"]},
          "s2": {"Id": "s2", "Name": "Quiet Show", "Type": "Series", "Genres": []}}


def episode(item_id: str, series: str, number: int, genres: list[str] | None = None, minutes: int = 5000) -> dict:
    return {"Id": item_id, "Name": f"Episode {number}", "Type": "Episode", "SeriesId": series,
            "SeriesName": SERIES[series]["Name"], "IndexNumber": number, "ParentIndexNumber": 1,
            "Genres": genres or [], "RunTimeTicks": 30_000_000_000, "DateCreated": ago(minutes)}


LIBRARY = [episode("ep-s1-1", "s1", 1), episode("ep-s1-2", "s1", 2, ["Comedy"]), episode("ep-s2-1", "s2", 1),
           {"Id": "m1", "Name": "Arrival", "Type": "Movie", "Genres": ["Action"], "RunTimeTicks": 60_000_000_000,
            "DateCreated": ago(6000)}]
calls: list[tuple[str, Any]] = []


class FakeJellyfin:
    """A Jellyfin with one library of series and a movie; it pages, lists series and looks items up by id."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        pass

    async def __aenter__(self) -> "FakeJellyfin":
        return self

    async def __aexit__(self, *args: Any) -> bool:
        return False

    async def users(self) -> list[dict]:
        return []

    async def _first_admin_id(self) -> str | None:
        return None

    async def virtual_folders(self) -> list[dict]:
        return [{"ItemId": "lib-tv", "Name": "TV", "CollectionType": "tvshows"}]

    async def item_count(self, parent_id: str | None = None, **kwargs: Any) -> int:
        return len(LIBRARY)

    async def iter_items(self, page_size: int = 300, item_types: str = "Movie,Episode", parent_id: str | None = None):
        calls.append(("iter_items", item_types))
        source = list(SERIES.values()) if item_types == "Series" else LIBRARY
        for item in source:
            yield dict(item)

    async def items_page(self, start: int, limit: int, *args: Any, **kwargs: Any) -> dict[str, Any]:
        ordered = sorted(LIBRARY, key=lambda item: item["DateCreated"], reverse=True)
        return {"Items": [dict(item) for item in ordered[start:start + limit]], "TotalRecordCount": len(ordered)}

    async def saved_since(self, *_: Any) -> list[str]:
        return []

    async def items_by_ids(self, ids: list[str]) -> list[dict]:
        calls.append(("items_by_ids", sorted(ids)))
        return [dict(SERIES[i]) for i in ids if i in SERIES] + [dict(i) for i in LIBRARY if i["Id"] in ids]

    async def storage(self) -> dict:
        return {}

    _pages = JellyfinClient._pages
    recent_items = JellyfinClient.recent_items


substitute(scanner, "JellyfinClient", FakeJellyfin)


def genres(item_id: str) -> str:
    return str(db.query_value("SELECT genres FROM items WHERE id = ?", (item_id,), default="") or "")


print("--- the full sync ---")
result = asyncio.run(scanner.sync_library())
check(result.get("status") == "ok", "the full sync runs", repr(result)[:160])
check(genres("ep-s1-1") == "Drama|Sci-Fi", "an episode without genres takes its series' genres", genres("ep-s1-1"))
check(genres("ep-s1-2") == "Comedy", "an episode with genres of its own keeps them", genres("ep-s1-2"))
check(genres("ep-s2-1") == "", "a series without genres gives none", repr(genres("ep-s2-1")))
check(genres("m1") == "Action", "a movie keeps its genres")
series_reads = [c for c in calls if c == ("iter_items", "Series")]
check(len(series_reads) == 1 and not any(c[0] == "items_by_ids" and "s1" in c[1] for c in calls),
      "the series of a library are read once, no series is asked for one by one", repr(calls))

print("--- the quick sync ---")
calls.clear()
LIBRARY.append(episode("ep-s1-3", "s1", 3, minutes=1))
asyncio.run(scanner.sync_recent())
check(genres("ep-s1-3") == "Drama|Sci-Fi", "a new episode from the quick sync takes its series' genres",
      genres("ep-s1-3"))
by_id = [c[1] for c in calls if c[0] == "items_by_ids"]
# The quick sync saves again the newest titles it knew too (its boundary goes a few minutes back on purpose), so it
# asks for their series as well - by id, in one request, never by listing the whole library's series.
check(("iter_items", "Series") not in calls and len(by_id) == 1 and "s1" in by_id[0],
      "the quick sync asks by id only for the series of the episodes it saves, in one request", repr(calls))

print("--- a Jellyfin that cannot list series does not stop the sync ---")


class NoSeriesJellyfin(FakeJellyfin):
    async def iter_items(self, page_size: int = 300, item_types: str = "Movie,Episode", parent_id: str | None = None):
        if item_types == "Series":
            raise RuntimeError("no series here")
        async for item in FakeJellyfin.iter_items(self, page_size, item_types, parent_id):
            yield item


substitute(scanner, "JellyfinClient", NoSeriesJellyfin)
with db.connect() as conn:
    conn.execute("UPDATE items SET genres = NULL WHERE id = 'ep-s1-1'")
    conn.commit()
result = asyncio.run(scanner.sync_library())
check(result.get("status") == "ok" and genres("ep-s1-1") == "Drama|Sci-Fi",
      "the series' genres are then asked for by id, the sync goes on", f"{result.get('status')} {genres('ep-s1-1')}")

print("--- a Jellyfin that cannot be asked about series keeps the genres the library has ---")


class SeriesDownJellyfin(NoSeriesJellyfin):
    async def items_by_ids(self, ids: list[str]) -> list[dict]:
        raise RuntimeError("series lookups fail")


substitute(scanner, "JellyfinClient", SeriesDownJellyfin)
result = asyncio.run(scanner.sync_library())
check(result.get("status") == "ok" and genres("ep-s1-1") == "Drama|Sci-Fi" and genres("ep-s1-2") == "Comedy",
      "an episode keeps its stored genres when its series cannot be read (and one with its own keeps those)",
      f"{result.get('status')} {genres('ep-s1-1')!r} {genres('ep-s1-2')!r}")
LIBRARY.append(episode("ep-s1-4", "s1", 4, minutes=1))
asyncio.run(scanner.sync_recent())
check(genres("ep-s1-3") == "Drama|Sci-Fi" and genres("ep-s1-4") == "",
      "the quick sync too: a stored episode keeps them, a new one has none to keep",
      f"{genres('ep-s1-3')!r} {genres('ep-s1-4')!r}")

print(f"\nDONE - failures: {failures}")
sys.exit(1 if failures else 0)
