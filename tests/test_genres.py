"""The genre cards of movies and series (jellyscope/stats/genres.py): what is watched by genre, and the library by
genre. A title with several genres counts towards each; a series counts once in the library, not per episode.

Run: .venv/bin/python tests/test_genres.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))

_tmp = tempfile.mkdtemp()
os.environ["JELLYFIN_URL"] = "http://127.0.0.1:1"
os.environ["JELLYFIN_API_KEY"] = "test-key"
os.environ["JELLYSCOPE_HOME"] = _tmp
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "genres.db")
os.environ["SECRET_KEY"] = "test-secret-key"
os.environ["JELLYSCOPE_DEMO"] = "0"

from fastapi.testclient import TestClient  # noqa: E402

from jellyscope import accounts, cards, db, stats, web  # noqa: E402

failures = 0


def check(condition: bool, label: str, detail: str = "") -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label} {detail}")
    if not condition:
        failures += 1


db.init_db()
ITEMS = [  # id, name, type, library, series id, genres, archived
    ("m1", "Drama One", "Movie", "lib-m", None, "Drama", 0),
    ("m2", "Drama Comedy", "Movie", "lib-m", None, "Drama|Comedy", 0),
    ("m3", "No Genre", "Movie", "lib-m", None, None, 0),
    ("m4", "Gone", "Movie", "lib-m", None, "Western", 1),
    ("e1", "Pilot", "Episode", "lib-s", "s1", "Sci-Fi", 0),
    ("e2", "Second", "Episode", "lib-s", "s1", "Sci-Fi", 0),
    ("e3", "Third", "Episode", "lib-s", "s1", "Sci-Fi", 0),
    ("x1", "Marked", "Movie", "lib-m", None, "<b>X</b>", 0),
]
PLAYS = [("m1", "Movie", 2), ("m2", "Movie", 1), ("m3", "Movie", 1), ("e1", "Episode", 1), ("e2", "Episode", 1),
         ("e3", "Episode", 1), ("x1", "Movie", 0.1), ("song", "Audio", 5)]
now = datetime.now(UTC)
with db.connect() as conn:
    conn.execute("INSERT INTO libraries (id, name, collection_type) VALUES ('lib-m', 'Movies', 'movies')")
    conn.execute("INSERT INTO libraries (id, name, collection_type) VALUES ('lib-s', 'Shows', 'tvshows')")
    for item_id, name, kind, library, series, genres, gone in ITEMS:
        conn.execute("INSERT INTO items (id, name, type, library_id, series_id, series_name, genres, is_missing)"
                     " VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (item_id, name, kind, library, series,
                                                          "Severance" if series else None, genres, gone))
    conn.execute("INSERT INTO items (id, name, type, library_id, genres) VALUES ('song', 'Song', 'Audio', NULL, 'Rock')")
    # A second copy of "Drama One" in the same library (scanner/copies.py gives it the main copy's id).
    conn.execute("INSERT INTO items (id, name, type, library_id, main_id, genres) VALUES"
                 " ('m1-copy', 'Drama One', 'Movie', 'lib-m', 'm1', 'Drama')")
    for number, (item_id, kind, hours) in enumerate(PLAYS):
        when = (now - timedelta(days=2, hours=number)).strftime("%Y-%m-%d %H:%M:%S")
        conn.execute(
            "INSERT INTO playback (session_key, user_id, user_name, item_id, item_name, item_type, client, device_name,"
            " play_method, started_at, last_seen_at, watched_seconds, paused_seconds, is_paused, is_active)"
            " VALUES (?, 'u1', 'Eva', ?, ?, ?, 'Web', 'TV', 'DirectPlay', ?, ?, ?, 0, 0, 0)",
            (f"genres-{number}", item_id, item_id, kind, when, when, int(hours * 3600)))
    conn.commit()

watched = stats.watched_genres(30)
by_label = {row["label"]: row for row in watched}
check([row["label"] for row in watched[:3]] == ["Drama", "Sci-Fi", "Comedy"]
      and round(by_label["Drama"]["hours"], 1) == 3.0 and round(by_label["Sci-Fi"]["hours"], 1) == 3.0
      and round(by_label["Comedy"]["hours"], 1) == 1.0,
      "watched by genre: a title counts towards each of its genres, ties by name", repr(watched)[:200])
check("Rock" not in by_label, "music is no watching")
movies = {row["label"] for row in stats.watched_genres(30, kind=stats.KIND_MOVIE)}
check("Sci-Fi" not in movies and "Drama" in movies, "movies only: no series' genres", repr(sorted(movies)))
series = {row["label"] for row in stats.watched_genres(30, kind=stats.KIND_SERIES)}
check(series == {"Sci-Fi"}, "series only", repr(sorted(series)))

library = {row["label"]: row["titles"] for row in stats.video_library_genres()}
check(library.get("Drama") == 2 and library.get("Sci-Fi") == 1 and library.get("Comedy") == 1,
      "the library by genre: a series is one title, not three episodes, a movie's two copies one", repr(library))
check("Western" not in library and "Rock" not in library, "an archived title and music are not in the library's genres")

check({"genres", "library_genres"} <= set(cards.BY_KEY), "both cards are in the registry - the dashboards offer them")
accounts.create("admin", "longpassword", is_admin=True)
client = TestClient(web.app)
client.post("/login", data={"username": "admin", "password": "longpassword"})
overview = client.get("/video/overview").text
check("Drama" in overview and "Sci-Fi" in overview, "the video overview shows the genre card")
check("&lt;b&gt;X&lt;/b&gt;" in overview and "<b>X</b>" not in overview, "a genre is written as text, not as HTML")
library_page = client.get("/library").text
check("Drama" in library_page and "Genres in the library" in library_page, "the Library page shows the library's genres")

print("--- the card's own Movies / TV shows switch ---")


def genre_card(html: str) -> str:
    start = html.find('id="genres-card"')
    return html[start:html.find('data-card-key="', start)] if start >= 0 else ""


movies_card = genre_card(client.get("/video/overview?genres_kind=movies").text)
check("Drama" in movies_card and "Sci-Fi" not in movies_card and 'class="chip active"' in movies_card
      and 'data-kind="movies"' in movies_card, "?genres_kind=movies: the card shows the movies' genres only",
      movies_card[:120])
partial = client.get("/video/partials/genres?kind=series")
check(partial.status_code == 200 and "Sci-Fi" in partial.text and "Drama" not in partial.text,
      "the card's fragment for the switch: TV shows only", str(partial.status_code))
check("Sci-Fi" in genre_card(client.get("/video/overview").text)
      and "Drama" not in genre_card(client.get("/video/overview").text),
      "the choice holds in the session, like the other cards' switches")
check("Drama" in genre_card(client.get("/video/overview?genres_kind=both").text), "both again")

print(f"\nDONE - failures: {failures}")
sys.exit(1 if failures else 0)
