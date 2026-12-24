# -*- coding: utf-8 -*-
r"""The life of a Seerr request in its less common moments (audit of 22 Dec 2026, A8).

A) Seerr installed anew, or restored from an older backup, gives its requests the old numbers again: the stored ones stay (as
   deleted in Seerr) and the new ones are new - with their own title, poster and times, and with a webhook.
B) A request for a further season of a series that is partly in the library is not in the library when it is approved: Seerr
   leaves the series "partly available" (MediaRequestSubscriber.updateParentStatus). A season coming episode by episode is.
C) A completed request whose title was deleted and asked for again keeps its state; the new request has its own.
D) A declined request whose title was put on the blocklist is missing from Seerr's list and still is no deleted one.
E) A waiting request does not count as being in the library.
F) When Seerr cannot reach TMDB, the page waits for all the names together no longer than for one.
G) The API: the requests of a period without a look at the posters and at who watched.
H) "Nobody started" does not say that everything was watched while nothing requested is in the library.

The made-up Seerr answers by the rules of the real 3.5: server/routes/request.ts (the list has the seasons asked for but not
the title's and leaves the blocklist out; request/<id> has both).

Run:
    .venv/bin/python tests/test_seerr_life.py
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import time
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))
sys.path.insert(0, str(PROJECT / "tests"))

_tmp = tempfile.mkdtemp()
os.environ["JELLYSCOPE_HOME"] = _tmp
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "seerr-life.db")
os.environ["SECRET_KEY"] = "seerr-life-test-key-0123456789abcdef"
os.environ["JELLYFIN_URL"] = "http://jellyfin.test"
os.environ["JELLYFIN_API_KEY"] = "test-key"
os.environ["JELLYSCOPE_DEMO"] = "0"

import httpx  # noqa: E402

from fastapi.testclient import TestClient  # noqa: E402

from _apps import connect_seerr, seerr_client  # noqa: E402
from _package import substitute  # noqa: E402
from jellyscope import accounts, cards, cards_seerr, db, seerr, stats, web  # noqa: E402
from jellyscope.webhooks import sources  # noqa: E402

failures = 0


def check(condition: bool, label: str, detail: Any = "") -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label}{'' if condition else f' ({detail})'}")
    if not condition:
        failures += 1


def ago(**kwargs: float) -> datetime:
    return datetime.now(UTC).replace(microsecond=0) - timedelta(**kwargs)


def iso(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%S.000Z")


class Seerr:
    """The made-up Seerr: its titles (with the state of every season) and its requests."""

    def __init__(self) -> None:
        self.titles: dict[tuple[str, int], dict[str, Any]] = {}
        self.requests: list[dict[str, Any]] = []
        self.asked: list[str] = []
        self.names_hang = self.one_fails = False

    def title(self, tmdb: int, name: str, status: int, kind: str = "movie", seasons: dict[int, int] | None = None,
              jellyfin: str = "") -> dict[str, Any]:
        self.titles[kind, tmdb] = {"name": name, "seasons": seasons or {}, "media": {
            "tmdbId": tmdb, "mediaType": kind, "status": status, "status4k": 1, "jellyfinMediaId": jellyfin or None,
            "createdAt": iso(ago(days=50)), "mediaAddedAt": iso(ago(days=50))}}
        return self.titles[kind, tmdb]["media"]

    def request(self, tmdb: int, status: int, kind: str = "movie", who: str = "anna", created: datetime | None = None,
                seasons: tuple[int, ...] = ()) -> dict[str, Any]:
        record = {"id": len(self.requests) + 1, "type": kind, "tmdb": tmdb, "status": status, "who": who, "is4k": False,
                  "created": created or ago(days=2), "seasons": seasons}
        self.requests.append(record)
        return record

    def record(self, r: dict[str, Any], alone: bool) -> dict[str, Any]:
        title = self.titles[r["type"], r["tmdb"]]
        media = dict(title["media"])
        if alone:                          # only request/<id> has the title's seasons
            media["seasons"] = [{"seasonNumber": n, "status": s, "status4k": 1} for n, s in title["seasons"].items()]
        return {"id": r["id"], "type": r["type"], "status": r["status"], "is4k": r["is4k"], "createdAt": iso(r["created"]),
                "updatedAt": iso(r["created"]), "media": media, "seasons": [{"seasonNumber": n, "status": 2} for n in r["seasons"]],
                "requestedBy": {"id": 1, "displayName": r["who"], "jellyfinUserId": r["who"][0] * 32}}

    def handler(self, request: httpx.Request) -> httpx.Response:
        path, params = request.url.path.split("/api/v1/", 1)[-1], request.url.params
        self.asked.append(path)
        if path == "request":
            listed = [r for r in self.requests if self.titles[r["type"], r["tmdb"]]["media"]["status"] != 6
                      and (params["filter"] != "pending" or r["status"] == 1)]
            listed.sort(key=lambda r: (r["created"], r["id"]), reverse=params["sortDirection"] == "desc")
            page = listed[int(params["skip"]):int(params["skip"]) + int(params["take"])]
            return httpx.Response(200, json={"pageInfo": {"results": len(listed)}, "results": [self.record(r, False) for r in page]})
        if path.startswith("request/"):
            if self.one_fails:
                return httpx.Response(500, json={})
            found = next((r for r in self.requests if r["id"] == int(path.split("/")[1])), None)
            return httpx.Response(200, json=self.record(found, True)) if found else httpx.Response(404, json={})
        kind, _, tmdb = path.partition("/")
        title = self.titles.get((kind, int(tmdb))) if tmdb.isdigit() else None
        if title:
            return httpx.Response(200, json={"title" if kind == "movie" else "name": title["name"], "posterPath": f"/{kind}{tmdb}.jpg"})
        return httpx.Response(200, json={}) if path == "settings/public" else httpx.Response(404, json={})


told: list[tuple[str, dict[str, Any]]] = []
sources.delivery.emit = lambda event, data, *a, **k: told.append((event, data))
db.init_db()
connect_seerr()
ACCOUNT = {"id": 1, "username": "admin", "is_admin": True}
restore = None


def use(made_up: Seerr) -> Seerr:
    """From now on the application talks to this Seerr."""
    global restore
    if restore:
        restore()

    async def answer(request: httpx.Request) -> httpx.Response:
        if made_up.names_hang and "/movie/" in request.url.path:
            await asyncio.sleep(2)
        return made_up.handler(request)

    restore = substitute(seerr, "SeerrClient", seerr_client(answer))
    seerr.live.CACHE.clear()
    seerr.live._TITLES.clear()
    return made_up


def sync() -> dict[str, int]:
    told.clear()
    result = asyncio.run(seerr.synchronize())
    seerr.live.CACHE.clear()
    return result


def groups(title: str) -> list[str]:
    """The states of the title's requests from the oldest, as the statistics have them."""
    return [r["group"] for r in reversed(stats.seerr_latest(100, 1000)) if r["title"] == title]


def strip() -> dict[str, str]:
    """What "Latest requests" shows: {title: state}."""
    card = [c for c in cards_seerr.CARDS if c.key == "seerr_latest"]
    return {r["title"]: r["group"] for r in cards.data_for(card, 100, None, ACCOUNT)["seerr_latest"]["rows"]}


print("--- A) Seerr installed anew: the numbers start again ---")
first = use(Seerr())
for n in range(1, 6):
    first.title(100 + n, f"Old {n}", 5)
    first.request(100 + n, 5, created=ago(days=60 - n))
sync()
second = use(Seerr())
for n, name in enumerate(("Dune", "Heat"), start=1):
    second.title(200 + n, name, 2)
    second.request(200 + n, 1, created=ago(minutes=n), who="boris")
check(strip().get("Dune") == "waiting" and strip().get("Heat") == "waiting", "the live card has their own names before the sync", strip())
result = sync()
stored: dict[str, dict[str, Any]] = defaultdict(lambda: defaultdict(str), {r["title"]: dict(r) for r in db.query_all("SELECT * FROM seerr_request")})
check(result["new_count"] == 2 and set(stored) == {"Dune", "Heat", *(f"Old {n}" for n in range(1, 6))}, "two new requests, the five old ones stay",
      (result, sorted(stored)))
check(all(stored[f"Old {n}"]["deleted_at"] for n in range(1, 6)) and not stored["Dune"]["deleted_at"], "the old ones as deleted in Seerr")
check([stored[f"Old {n}"]["id"] for n in (1, 2)] == [-2, -1] and stored["Dune"]["id"] == 1, "the moved ones below zero, in their order",
      [r["id"] for r in stored.values()])
check(stored["Dune"]["poster"] == "/movie201.jpg" and stored["Old 1"]["poster"] == "/movie101.jpg", "each has its own poster")
check(sorted((e, d["title"]) for e, d in told) == [("seerr.request.new", "Dune"), ("seerr.request.new", "Heat")], "the webhooks tell of the two new ones only", told)
again = sync()
check(again["new_count"] == 0 and not told and len(db.query_all("SELECT id FROM seerr_request")) == 7, "the next sync changes nothing", again)
second.title(203, "Alien", 2)
second.requests[0]["tmdb"] = 203           # and once more: the numbers below zero go on
sync()
check({r["id"] for r in db.query_all("SELECT id FROM seerr_request WHERE id < 0")} == {-3, -2, -1}, "moved again: the next number below zero")

print("--- B) a further season of a series that is partly there ---")
s = use(Seerr())
asyncio.run(seerr.delete_downloaded_data())
SERIES = "e" * 32
s.title(77, "The Expanse", 4, "tv", {1: 5, 2: 5, 3: 3}, SERIES)
season = s.request(77, 1, "tv", seasons=(3,), created=ago(days=3))
s.title(88, "Severance", 4, "tv", {1: 4}, "f" * 32)
s.request(88, 2, "tv", seasons=(1,), created=ago(days=20))
s.title(99, "Dark", 5, "tv", {1: 5, 2: 5}, "d" * 32)
s.request(99, 2, "tv", seasons=(1, 2), created=ago(days=25))
with db.connect() as conn:
    conn.execute("INSERT INTO users (id, name) VALUES (?, ?)", ("a" * 32, "anna"))
    conn.execute("INSERT INTO items (id, name, type, series_id, series_name, parent_index_number, index_number) VALUES ('e1', 'One', 'Episode', ?, 'The Expanse', 1, 1)", (SERIES,))
    conn.execute("INSERT INTO playback (session_key, user_id, item_id, item_type, started_at, last_seen_at, watched_seconds) VALUES ('p', ?, 'e1', 'Episode', ?, ?, 2000)",
                 ("a" * 32, ago(hours=1).strftime(db.TIME_FORMAT), ago(minutes=20).strftime(db.TIME_FORMAT)))
sync()
check(groups("The Expanse") == ["waiting"], "it waits", groups("The Expanse"))
print("--- E) and does not count as being in the library ---")
who = {r["user_name"]: r for r in stats.seerr_requesters(100)}
check(who["anna"]["available"] == 2 and who["anna"]["watched_it_self"] == 0, "\"Who requests\": the two others are there", who["anna"])
check(stats.seerr_watching(100)["available_count"] == 2, "\"Requested and watched?\" the same", stats.seerr_watching(100)["available_count"])
season["status"] = 2
s.asked.clear()
check(strip()["The Expanse"] == "approved" and s.asked.count("request/1") == 1, "approved a moment ago: the live card asks for its seasons", (strip(), s.asked))
sync()
check(groups("The Expanse") == ["approved"], "approved, not available yet", groups("The Expanse"))
check([(e, d["to"]) for e, d in told] == [("seerr.request.status", "approved")], "the webhook says approved", told)
s.asked.clear()
check(strip()["The Expanse"] == "approved" and not [a for a in s.asked if a.startswith("request/")], "the live card knows it from the sync", s.asked)
check(groups("Severance") == ["available"], "a season coming episode by episode is in the library", groups("Severance"))
check(groups("Dark") == ["available"], "so is an approved request of an older Seerr (without \"completed\")", groups("Dark"))
s.asked.clear()
sync()
check([a for a in s.asked if a.startswith("request/")] == ["request/1"], "an hour later Seerr is asked only about the season that has not come yet", s.asked)
s.one_fails = True
sync()
check(groups("The Expanse") == ["approved"] and not told, "Seerr does not answer about it this time: what it said the last time holds", (groups("The Expanse"), told))
s.one_fails = False
season["status"], s.titles["tv", 77]["seasons"][3] = 5, 5
sync()
check(groups("The Expanse") == ["available"] and [(e, d["to"]) for e, d in told] == [("seerr.request.status", "available")], "the season came: available", told)
with db.connect() as conn:
    conn.execute("UPDATE seerr_request SET status = 2, media_status = 4 WHERE id = 1")           # as stored before this version
season["status"], s.titles["tv", 77]["seasons"][3] = 2, 3
sync()
check(groups("The Expanse") == ["approved"] and not told, "a state corrected after the update is no news for the webhooks", told)

print("--- C) completed, deleted from the library, asked for again ---")
movie = s.title(10, "Heat", 5)
s.request(10, 5, created=ago(days=40))
sync()
check(groups("Heat") == ["available"], "in the library")
movie["status"] = 7
sync()
check(groups("Heat") == ["removed"], "gone from the library", groups("Heat"))
movie["status"] = 2
s.request(10, 1, who="boris", created=ago(minutes=10))
sync()
check(groups("Heat") == ["removed", "waiting"], "the old request stays what it was, the new one waits", groups("Heat"))
check([e for e, _ in told] == ["seerr.request.new"], "the webhooks tell of the new one only", told)

print("--- D) declined and put on the blocklist ---")
cats = s.title(11, "Cats", 1)
s.request(11, 3, created=ago(days=1))
s.title(12, "Later", 5)
s.request(12, 5, created=ago(hours=20))
sync()
check(strip()["Cats"] == "declined", "declined")
cats["status"] = 6
sync()
check(groups("Cats") == ["declined"] and strip()["Cats"] == "declined", "still declined, on the live card too", (groups("Cats"), strip()["Cats"]))
del s.requests[next(i for i, r in enumerate(s.requests) if r["tmdb"] == 11)]
sync()
check(groups("Cats") == ["deleted"], "deleted in Seerr: deleted", groups("Cats"))

print("--- G) the API's requests ---")
queries: list[str] = []
real_query = db.Connection.execute


def counted(self: Any, sql: str, params: Any = ()) -> Any:
    queries.append(sql)
    return real_query(self, sql, params)


db.Connection.execute = counted
requests = stats.seerr_requests(100)
db.Connection.execute = real_query
check([(r["request_id"], r["group"]) for r in requests] == [(r["request_id"], r["group"]) for r in stats.seerr_latest(100, 1000)], "the same rows and states as the page")
check(len(queries) == 2 and not any("playback" in q or "items" in q for q in queries), "out of two queries, neither for posters nor for plays", queries)

print("--- F) TMDB out of Seerr's reach ---")
hanging = use(Seerr())
for n in range(24):
    hanging.title(500 + n, f"New {n}", 2)
    hanging.request(500 + n, 1, created=ago(minutes=n + 1))
hanging.names_hang = True
seerr.live.LIVE_TIMEOUT = httpx.Timeout(0.3)
started = time.monotonic()
state = asyncio.run(seerr.pending())
took = time.monotonic() - started
check(state["available"] and state["count"] == 24 and took < 1.5, "twenty names that hang cost one wait, not four", f"{took:.1f} s")
check(state["requests"][0]["title"] == "TMDB 523", "their requests show the TMDB id", state["requests"][0]["title"])
restore()

print("--- H) nobody started ---")
accounts.create("admin", "longpassword", is_admin=True)
browser = TestClient(web.app)
browser.post("/login", data={"username": "admin", "password": "longpassword"})


def nobody_started() -> str:
    seerr.live.CACHE.clear()
    page = browser.get("/seerr?days=100").text
    return page[page.index("<h2>Nobody started"):].split("chart-empty\">")[1].split("<")[0]


ALL_WATCHED = "Somebody has watched everything that was requested."
s = use(Seerr())
asyncio.run(seerr.delete_downloaded_data())
check(nobody_started() == "No data yet", "nothing was requested", nobody_started())
series = s.title(77, "The Expanse", 2, "tv", {1: 2}, SERIES)
season = s.request(77, 1, "tv", seasons=(1,), created=ago(days=3))
sync()
check(nobody_started() == "No data yet", "nothing came yet", nobody_started())
series["status"], season["status"] = 5, 5
sync()
check(nobody_started() == ALL_WATCHED, "the one that came was watched", nobody_started())

print()
print(f"DONE - failures: {failures}")
sys.exit(1 if failures else 0)
