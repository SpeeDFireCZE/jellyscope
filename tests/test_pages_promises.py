# -*- coding: utf-8 -*-
r"""What the pages promise and did not keep (audit of 22 Dec 2026, A9).

A) Hidden names: neither the order of equal rows, nor the administrator's badge tells who "Viewer 3" is, and a play without a
   person is no link to a page of nobody.
B) A link leads where the account may go; a title and a viewer without one get it.
C) A viewer's History: the filter offers what they played themselves, their own name is no filter, and a filter that finds
   nothing says so. A play without a name is not called "None".
D) Opening the Library writes nothing - while something else writes, the page still opens.
E) An installation without Jellyfin's address: one step is missing, nothing is broken.
F) An address typed in, or not for this account: a page that says what is true.
G) A page is compressed on its way, the release notes are drawn once and a condition of many cards is asked once.
H) A dashboard stored twice (two saves at the same moment on PostgreSQL) has every card once.
I) One main heading on every page; the chosen chip or tab says so to a screen reader too.
J) The state of the last run is in the reader's language, and two columns are called by what is in them.

Run:
    .venv/bin/python tests/test_pages_promises.py
"""
from __future__ import annotations

import asyncio
import html
import os
import re
import sqlite3
import sys
import tempfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))

_tmp = tempfile.mkdtemp()
os.environ["JELLYSCOPE_HOME"] = _tmp
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "pages-promises.db")
os.environ["SECRET_KEY"] = "pages-promises-test-key-0123456789abcdef"
os.environ["JELLYFIN_URL"] = ""
os.environ["JELLYFIN_API_KEY"] = ""
os.environ["JELLYSCOPE_DEMO"] = "0"

from fastapi.testclient import TestClient  # noqa: E402

from jellyscope import access, accounts, api, cards, collector, db, importers, release_notes, stats, updates, web  # noqa: E402

failures = 0


def check(condition: bool, label: str, detail: Any = "") -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label}{'' if condition else f' ({detail})'}")
    if not condition:
        failures += 1


def ago(**kwargs: float) -> str:
    return (datetime.now(UTC) - timedelta(**kwargs)).strftime(db.TIME_FORMAT)


def text_of(page: str) -> str:
    """What a person reads of the page's content: no tags, one space."""
    content = re.sub(r"(?s)<script.*?</script>", "", page).split('class="main"')[-1]
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", content)))


PASSWORD = "longpassword"
db.init_db()
accounts.create("admin", PASSWORD, is_admin=True)
accounts.create("reader", PASSWORD)
accounts.create("viewer", PASSWORD)

# Six viewers whose ids do not follow the alphabet; the last one runs Jellyfin.
NAMES = ["Zuzana", "Adam", "Mirek", "Bara", "Karel", "Lucie"]
IDS = {name: str(n) * 32 for n, name in enumerate(NAMES, 1)}
OWN = "Zuzana"
db.set_setting(access.LOGIN_KEY, "1")
with db.connect() as conn:
    conn.execute("UPDATE accounts SET jellyfin_user_id = ? WHERE username = 'viewer'", (IDS[OWN],))
    conn.executemany("INSERT INTO users (id, name, is_administrator, nickname_order) VALUES (?, ?, ?, ?)",
                     [(IDS[name], name, int(name == "Lucie"), n) for n, name in enumerate(NAMES, 1)])
    conn.executemany("INSERT INTO libraries (id, name, collection_type) VALUES (?, ?, ?)",
                     [("films", "Films", "movies"), ("shows", "Shows", "tvshows"), ("songs", "Songs", "music"), ("reads", "Reads", "books")])
    conn.executemany("INSERT INTO items (id, name, type, library_id, series_id, series_name, runtime_ticks, path, size_bytes) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                     [("dune", "Dune", "Movie", "films", None, None, 36_000_000_000, "/media/dune.mkv", 10 ** 9),
                      ("long", "Long film", "Movie", "films", None, None, 360_000_000_000, "/media/long.mkv", 10 ** 9),
                      ("e1", "Pilot", "Episode", "shows", "show", "The Show", 360_000_000_000, "/media/e1.mkv", 10 ** 9)])
    conn.execute("INSERT INTO music_artist (id, name) VALUES ('artist', 'The Band')")
    conn.execute("INSERT INTO music_album (id, name, artist_id, artist, library_id) VALUES ('album', 'First Album', 'artist', 'The Band', 'songs')")
    conn.execute("INSERT INTO music_track (id, name, album_id, album, artist_id, artist, runtime_ticks, library_id)"
                 " VALUES ('song', 'A Song', 'album', 'First Album', 'artist', 'The Band', 2400000000, 'songs')")
    conn.execute("INSERT INTO book (id, kind, name, title, author, title_key, library_id) VALUES ('novel', 'book', 'A Novel', 'A Novel', 'The Author', 'a novel|the author', 'reads')")
    plays = []
    for n, name in enumerate(NAMES, 1):
        player = "Own player" if name == OWN else f"Player of {name}"
        language = "cs" if name == OWN else "vi"
        for item, title, kind, library, series in (("dune", "Dune", "Movie", "films", None), ("long", "Long film", "Movie", "films", None),
                                                   ("e1", "Pilot", "Episode", "shows", "The Show"), ("song", "A Song", "Audio", "songs", None),
                                                   ("novel", "A Novel", "Book", "reads", None)):
            plays.append((f"{item}{n}", IDS[name], name, item, title, kind, series, library, player, language, ago(days=2, hours=n), 600))
    # An import that names nobody, a play Jellyfin gave no name, and an episode nobody knows a series of.
    plays += [("nobody", None, None, "dune", "Dune", "Movie", None, "films", "Import", None, ago(days=1), 600),
              ("nameless", IDS[OWN], OWN, "thing", None, "Video", None, None, "Own player", None, ago(days=1, hours=1), 600),
              ("orphan", IDS["Adam"], "Adam", "gone", "7th episode", "Episode", None, None, "Player of Adam", None, ago(days=1, hours=2), 3600)]
    conn.executemany("INSERT INTO playback (session_key, user_id, user_name, item_id, item_name, item_type, series_name, library_id, client, audio_language, started_at,"
                     " watched_seconds, last_seen_at, ended_at, play_method, is_active, language_confirmed)"
                     " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, started_at_, started_at_, 'DirectPlay', 0, 1)".replace("started_at_", "?"),
                     [(*play, play[10], play[10]) for play in plays])
    conn.execute("INSERT INTO playback (session_key, user_id, user_name, item_id, item_name, item_type, client, started_at, last_seen_at, watched_seconds, is_active)"
                 " VALUES ('live', ?, ?, 'thing', NULL, 'Video', 'Own player', ?, ?, 60, 1)", (IDS[OWN], OWN, ago(minutes=2), ago(seconds=2)))
db.forget_settings()
access.forget_devices()


def rights(name: str, areas: list[str], anonymise: bool) -> None:
    with db.connect() as conn:
        conn.execute("UPDATE accounts SET permissions = ? WHERE username = ?", (access.pack_permissions(areas, anonymise), name))


def browser(name: str) -> TestClient:
    client = TestClient(web.app, raise_server_exceptions=False)
    client.post("/login", data={"username": name, "password": PASSWORD}, follow_redirects=False)
    return client


EVERYTHING = [area.key for area in access.AREAS]
rights("reader", EVERYTHING, True)
rights("viewer", EVERYTHING, False)
admin, reader, viewer = browser("admin"), browser("reader"), browser("viewer")

print("--- A) hidden names stay hidden ---")
QUIET = "since=1.1.2001&until=2.1.2001"          # nobody watched anything: every row is equal


def order(page: str) -> list[str]:
    """The viewers of the table of the Users page, top down."""
    rows = page.split('data-card-key="users_table"')[-1].split("<tbody>")[1].split("</tbody>")[0]
    return [html.unescape(name).strip() for name in re.findall(r'(?s)<td class="strong">\s*(?:<a [^>]*>)?([^<]+)', rows)]


check(order(admin.get(f"/users?{QUIET}").text) == sorted(NAMES), "the administrator has the equal rows by name", order(admin.get(f"/users?{QUIET}").text))
shown = order(reader.get(f"/users?{QUIET}").text)
alphabet = [f"Viewer {NAMES.index(name) + 1}" for name in sorted(NAMES)]
check(len(shown) == 6 and shown != alphabet, "with names hidden the equal rows do not follow the alphabet of the real names", shown)
check("administrator" not in text_of(reader.get("/users?days=30").text) and "administrator" in text_of(admin.get("/users?days=30").text),
      "with names hidden nobody has the administrator's badge - everybody knows who runs the server")

listed = api._for_owner({"account": dict(accounts.get_by_name("reader"))}, stats.user_table(30))
check(all(not row["is_administrator"] for row in listed), "the API does not say it either", listed)
equal = [{"user_id": IDS[name], "user_name": name, "watched_seconds": 60, "plays": 1} for name in sorted(NAMES)]
for what, people in (("listeners of a music library", stats.music_library._listeners(equal)), ("readers of a books library", stats.books_library._readers(equal))):
    check([p["user_name"] for p in people] == NAMES, f"{what}: equal times by the viewer's id, not by the name", [p["user_name"] for p in people])
for address in ("/history", "/library/films?tab=activity", "/item/dune"):
    page = reader.get(address).text
    check("Dune" in page and "hidden-?" not in page, f"{address}: a play without a person is no link to a page of nobody", re.findall(r'href="[^"]*hidden-\?[^"]*"', page)[:2])

print()
print("--- B) links ---")
overview = "/video/overview?days=30"
check('href="/settings?section=import"' in admin.get(overview).text, "the administrator is offered to match the titles without a counterpart")
page = reader.get(overview).text
check("Not shown:" in page and "/settings" not in page.split('class="main"')[-1], "a reader learns of them without a link that ends in \"You cannot open this\"")
for address, wanted in (("/library/films?tab=activity&days=30", f'class="hbar-link" href="/users/{IDS["Adam"]}"'),
                        ("/library/songs?tab=activity&days=30", 'class="hbar-link" href="/album/album"'),
                        ("/library/songs?tab=activity&days=30", f'class="hbar-link" href="/users/{IDS["Adam"]}"'),
                        ("/library/reads?tab=activity&days=30", 'class="hbar-link" href="/book/novel"'),
                        ("/library/reads?tab=activity&days=30", f'class="hbar-link" href="/users/{IDS["Adam"]}"')):
    check(wanted in admin.get(address).text, f"{address}: {wanted.split('href=')[1]}")
abandoned = admin.get("/video/insights?days=30").text.split('data-card-key="insight_postponed"')[-1].split('class="card-slot"')[0]
check('<a href="/item/long">Long film</a>' in abandoned and '<a href="/series/show">The Show</a>' in abandoned,
      "Started and abandoned: a film leads to its page, a series to its own", re.findall(r"<a [^>]*>[^<]*</a>", abandoned))
check(admin.get("/series/show").status_code == 200 and admin.get("/book/novel").status_code == 200, "and the pages are there")

print()
print("--- C) a viewer's History ---")
page = viewer.get("/history").text
offered = {select: [html.unescape(o) for o in re.findall(r'<option value="([^"]+)"', part.split("</select>")[0])]
           for select, part in ((name, page.split(f'<select id="f-{name}"')[1]) for name in ("client", "language"))}
check(offered == {"client": ["Own player"], "language": ["cs", "und"]}, "the filter offers only their own players and languages", offered)
check("Player of Adam" in admin.get("/history").text, "the administrator has everybody's")
check("Filter (1)" not in text_of(page) and "Clear filter" not in text_of(page).split("History filter")[0] and f'<span class="chip active">{OWN}</span>' not in page,
      "their own name is no filter: not counted, no chip, nothing to clear", text_of(page)[:200])
filtered = viewer.get("/history?client=Own+player").text
check("Filter (1)" in text_of(filtered) and "Clear filter" in text_of(filtered).split("History filter")[0], "a chosen player is")
nothing = text_of(admin.get("/history?search=no+such+title").text)
check("Nothing found." in nothing and "No history yet" not in nothing, "a filter that finds nothing says so, not that there is no history")
check("None" not in text_of(page) and "None" not in text_of(viewer.get(overview).text).split("everyone")[0], "a play without a name is not called None",
      re.findall(r".{30}None.{20}", text_of(page))[:2])
answer = admin.get("/history/new", params={"known_id": str(2 ** 63)})
check(answer.status_code == 200, "an edited address does not end in an error", answer.status_code)

print()
print("--- D) opening the Library writes nothing ---")
admin.get("/library")                                      # where the free space is from is noted once
written: list[str] = []
real_execute = db.Connection.execute


def noting(self: Any, sql: str, params: Any = ()) -> Any:
    if sql.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE")):
        written.append(" ".join(sql.split())[:60])
    return real_execute(self, sql, params)


db.Connection.execute = noting
try:
    code = admin.get("/library").status_code
finally:
    db.Connection.execute = real_execute
check(code == 200 and not written, "the second opening writes nothing", written)
if db.current_dialect() == "sqlite":
    other = sqlite3.connect(os.environ["DATABASE_PATH"])
    other.execute("BEGIN IMMEDIATE")
    started = time.monotonic()
    code = admin.get("/library").status_code
    took = time.monotonic() - started
    other.rollback()
    other.close()
    check(code == 200 and took < 5, "while something else writes, the page opens", f"{code} after {took:.1f} s")

print()
print("--- E) an installation without Jellyfin ---")


async def collect_for(seconds: float) -> None:
    task = asyncio.create_task(collector.run_forever())
    await asyncio.sleep(seconds)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


asyncio.run(collect_for(0.6))
panel = {name: re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", client.get("/account").text.split('class="sidebar-foot"')[1].split("btn-row")[0]))
         for name, client in (("admin", admin), ("reader", reader))}
check("Jellyfin is not connected yet" in panel["admin"] and "Connect Jellyfin" in panel["admin"] and "error" not in panel["admin"],
      "the panel says what is missing and leads there", panel["admin"])
check("Jellyfin is not connected yet" in panel["reader"] and "Connect Jellyfin" not in panel["reader"], "a reader is not sent to Settings", panel["reader"])


class FakeClient:
    def __init__(self, *_args: Any, **_kwargs: Any) -> None: ...
    async def __aenter__(self) -> FakeClient: return self
    async def __aexit__(self, *_: Any) -> bool: return False
    async def sessions(self) -> list[dict[str, Any]]: return []


real_client, collector.JellyfinClient = collector.JellyfinClient, FakeClient
db.set_setting("jellyfin_url", "http://jellyfin.test")
asyncio.run(collect_for(0.6))
check(db.get_setting(collector.STATUS_KEY, "") == "ok", "once the address is there the collector collects", db.get_setting(collector.STATUS_KEY, ""))
collector.JellyfinClient = real_client
db.set_setting("jellyfin_url", "")

print()
print("--- F) an address typed in, or not for this account ---")
answer = admin.get("/logout")
check("text/html" in answer.headers["content-type"] and "Page not found." in answer.text, "the address of a button is a page that says so, not a piece of JSON", answer.text[:80])
rights("reader", [], False)
rights("viewer", [], False)
for name, client, sentence in (("reader", reader, "The administrator decides what your account sees"), ("viewer", viewer, "You are signed in as a viewer")):
    answer = client.get("/network")
    check(answer.status_code == 403 and sentence in answer.text and answer.text.count("<h1") == 1, f"a {name} at a page not theirs: {sentence}", text_of(answer.text)[:160])
rights("reader", EVERYTHING, True)
rights("viewer", EVERYTHING, False)

print()
print("--- G) the work of a page ---")
packed = admin.get(overview, headers={"accept-encoding": "gzip"})
plain = admin.get(overview, headers={"accept-encoding": "identity"})
check(packed.headers.get("content-encoding") == "gzip" and int(packed.headers["content-length"]) * 5 < len(plain.content),
      "a page goes compressed, at least five times smaller", (packed.headers.get("content-encoding"), packed.headers.get("content-length"), len(plain.content)))
check("content-encoding" not in plain.headers and "Accept-Encoding" in packed.headers.get("vary", ""), "only to who asks for it")
check("content-encoding" not in admin.get("/health", headers={"accept-encoding": "gzip"}).headers, "a short answer stays as it is")
note = "### Fixes\n- one **bold** thing\n" * 3
drawn: list[int] = []
real_render = release_notes._render_escaped
release_notes._render_escaped = lambda *args: (drawn.append(1), real_render(*args))[1]
first, second = updates.notes_html(note), updates.notes_html(note)
release_notes._render_escaped = real_render
check(first == second and "<strong>bold</strong>" in first and len(drawn) == 1, "the notes of a release are drawn once", len(drawn))
asked: list[int] = []
offer = [card for card in cards.ALL_CARDS if card.available is cards.BY_KEY["music_albums"].available]
condition = offer[0].available
probe = [cards.replace(card, available=lambda real=condition: (asked.append(1), real())[1]) for card in offer[:1]] * 5
check([card.key for card in cards.allowed(probe, dict(accounts.get_by_name("admin")))] == [offer[0].key] * 5 and len(asked) == 1,
      "a condition many cards share is asked once", len(asked))
drawn_curves: list[int] = []
real_curve = stats.bandwidth_live
stats.bandwidth_live = lambda period: (drawn_curves.append(period if isinstance(period, int) else "own"), real_curve(period))[1]
for asked_period in ("days=365", "since=2025-01-01&until=2025-12-31", "days=7"):
    for _ in range(5):          # what the Network page asks every few seconds
        curve = admin.get(f"/partials/network-live?{asked_period}")
from jellyscope.web import dashboards  # noqa: E402

real_time, dashboards.time = dashboards.time, SimpleNamespace(monotonic=lambda: time.monotonic() + 120)
years = drawn_curves.count(365)
admin.get("/partials/network-live?days=365")
dashboards.time = real_time
check(drawn_curves.count(365) == years + 1, "two minutes later the curve is computed anew", drawn_curves)
stats.bandwidth_live = real_curve
check(curve.status_code == 200 and "live-card" in curve.text and [drawn_curves.count(period) in counts for period, counts in ((365, (1, 2)), ("own", (1, 2)), (7, (5,)))] == [True] * 3,
      "the live curve of a year is computed once a minute, a week's every time", (curve.status_code, drawn_curves))
counted: list[int] = []
real_count = importers.duplicate_playback_count
importers.duplicate_playback_count = lambda: (counted.append(1), real_count())[1]           # five seconds of a big server
for _ in range(3):
    tasks_page = admin.get("/settings?section=tasks").text
once = len(counted)
with db.connect() as conn:
    conn.execute("INSERT INTO scan_log (kind, status, started_at, finished_at) VALUES ('tidy', 'done', ?, ?)", (ago(minutes=1), ago(minutes=1)))
admin.get("/settings?section=tasks")
check(len(counted) == once + 1, "a task has ended meanwhile: counted again", counted)
del counted[once:]
with db.connect() as conn:
    conn.execute("INSERT INTO playback (session_key, user_id, user_name, item_id, item_name, item_type, started_at, last_seen_at, ended_at, watched_seconds, is_active)"
                 " SELECT session_key || '-again', user_id, user_name, item_id, item_name, item_type, started_at, last_seen_at, ended_at, watched_seconds, 0"
                 " FROM playback WHERE watched_seconds > 0 AND user_id IS NOT NULL AND item_id IS NOT NULL AND session_key NOT LIKE 'import:%' ORDER BY id LIMIT 1")
before, after = re.sub(r"\s+", " ", tasks_page), re.sub(r"\s+", " ", admin.get("/settings?section=tasks").text)
importers.duplicate_playback_count = real_count
check(once == 1 and len(counted) == 2 and before != after, "what the tidy-up would do is counted once while the data stay as they are", (once, len(counted)))
with db.connect() as conn:
    conn.execute("DELETE FROM playback WHERE session_key LIKE '%-again'")

print()
print("--- H) a dashboard stored twice ---")
with db.connect() as conn:
    conn.execute("DELETE FROM dashboard_layout")
    conn.executemany("INSERT INTO dashboard_layout (account_id, card_key, position, width) VALUES (NULL, ?, ?, ?)",
                     [(key, position, "half") for position, key in enumerate(("summary", "tiles", "genres")) for _ in range(2)])
check([card.key for card in cards.load_layout()] == ["summary", "tiles", "genres"], "every card is read once, in the order", [card.key for card in cards.load_layout()])

print()
print("--- I) headings and the chosen one ---")
db.set_setting(cards.ENABLED_KEY, "1")
db.set_setting(cards.NAME_KEY, "Home")
cards.save_layout([("now_playing", ""), ("summary", ""), ("watching_by_day", ""), ("most_watched", ""), ("genres", "")])
PAGES = [overview, "/dashboard", "/video/compare", "/video/insights", "/video/languages", "/music/overview", "/books/overview", "/library", "/library/films", "/library/films?tab=media",
         "/library/songs", "/library/reads", "/item/dune", "/users", f"/users/{IDS['Adam']}", "/history", "/network", "/account", "/settings?section=api", "/settings?section=log", "/settings?section=jellyfin"]
several, silent = [], []
for address in PAGES:
    page = admin.get(address).text
    if (count := len(re.findall(r"<h1[ >]", page))) != 1:
        several.append((address, count))
    content = page.split('class="main"')[-1]
    silent += [(address, tag) for tag in re.findall(r'<(?:a|button)\b[^>]*class="(?:chip )?active"[^>]*>', content) if 'aria-current="true"' not in tag]
check(not several, "every page has one main heading", several)
check(not silent, "every chosen chip and tab says so", silent[:3])
check(len(re.findall(r'aria-current="true"', admin.get("/video/compare").text)) >= 2, "a comparison: the chosen period of both sides")

print()
print("--- J) words ---")
with db.connect() as conn:
    conn.execute("INSERT INTO scan_log (kind, status, started_at, finished_at) VALUES ('library', 'stopped', ?, ?)", (ago(hours=1), ago(hours=1)))
db.set_setting("ui_language", "cs")
check("zastaveno" in admin.get("/settings?section=jellyfin").text, "the state of the last synchronisation is in the reader's language",
      re.findall(r"Poslední synchronizace.{120}", text_of(admin.get("/settings?section=jellyfin").text))[:1])
db.set_setting("ui_language", "en")
drawn_cards = admin.get("/partials/cards?keys=music_listeners,music_clients&days=30").text.split('data-card-key="')
heads = {part.split('"')[0]: re.findall(r"<th[^>]*>([^<]*)</th>", part) for part in drawn_cards[1:]}
check(heads.get("music_listeners") == ["Listener", "Listening", "Plays", "Most played artist"], "Listeners: the column of artists is called by them", heads)
check(heads.get("music_clients") == ["App", "Listening", "Plays", "Devices"], "Apps and devices: the column with their number says devices", heads)

print()
print("DONE - failures:", failures)
sys.exit(1 if failures else 0)
