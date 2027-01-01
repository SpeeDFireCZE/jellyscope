# -*- coding: utf-8 -*-
r"""The links from an unused title in Insights to Radarr, Sonarr and Seerr (jellyscope/app_links.py).

Watched:

* a movie leads to Radarr, an episode to its series in Sonarr, both to Seerr - each to the right page,
* no link for a title the app no longer has, for an app that is not connected, without a slug,
* the address for the browser wins over the one Jellyscope reads the app at, and no password gets into a link,
* the pages of a movie, an episode and a series have the links too,
* only an administrator gets the links - they carry the addresses of the server's apps,
* the form in Settings → *Arr saves the address, refuses a wrong one and a form without the field keeps it,
* the sync stores the series' slug, and a database from an older version gets the column.

Run:
    .venv/bin/python tests/test_app_links.py
"""
from __future__ import annotations

import os
import re
import sys
import tempfile
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))

_tmp = tempfile.mkdtemp()
os.environ["JELLYSCOPE_HOME"] = _tmp
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "links.db")
os.environ["SECRET_KEY"] = "testovaci-podpisovy-klic-dostatecne-dlouhy"
os.environ["JELLYFIN_URL"] = "http://127.0.0.1:1"
os.environ["JELLYFIN_API_KEY"] = "test-key"
os.environ["JELLYSCOPE_DEMO"] = "0"

from _apps import card_html, connect_radarr, connect_seerr, connect_sonarr, login, no_network  # noqa: E402

from jellyscope import accounts, db  # noqa: E402
from jellyscope.arr.sonarr import titles as sonarr_titles  # noqa: E402

failures = 0


def check(condition: bool, label: str) -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label}")
    if not condition:
        failures += 1


db.init_db()
no_network()
accounts.create("admin", "longpassword", is_admin=True)
accounts.create("reader", "longpassword", is_admin=False)

NOW, BEFORE = "2026-12-31 10:00:00", "2026-12-01 10:00:00"
with db.connect() as conn:
    conn.execute("INSERT INTO libraries (id, name, collection_type) VALUES ('lib', 'Library', 'movies')")
    conn.executemany(
        "INSERT INTO items (id, name, type, library_id, is_missing, size_bytes, tmdb_id, series_id, series_name)"
        " VALUES (?, ?, ?, 'lib', 0, 1000000000, ?, ?, ?)",
        [("m1", "In Radarr", "Movie", "603", None, None), ("m2", "Gone from Radarr", "Movie", "604", None, None),
         ("m3", "Without an id", "Movie", None, None, None),
         ("e1", "Pilot", "Episode", "1399", "ser1", "Thrones"), ("e2", "Other pilot", "Episode", "1400", "ser2", "No slug")])
    conn.executemany("INSERT INTO radarr_title (title_id, name, tmdb_id, synced_at) VALUES (?, ?, ?, ?)",
                     [(1, "In Radarr", "603", NOW), (2, "Gone from Radarr", "604", BEFORE)])
    conn.executemany("INSERT INTO sonarr_title (title_id, name, jellyfin_id, slug, synced_at) VALUES (?, ?, ?, ?, ?)",
                     [(1, "Thrones", "ser1", "game-of-thrones", NOW), (2, "No slug", "ser2", "", NOW)])

admin, reader = login("admin"), login("reader")


def links(client) -> dict[str, list[str]]:
    """{the title's id: the addresses of its links out} of the card on the page."""
    db.forget_settings()
    html = card_html(client.get("/video/insights").text, "insight_unused")
    return {m.group(1): re.findall(r'href="(https?://[^"]+)"', row)
            for row in html.split("<tr")[1:] if (m := re.search(r'href="/item/(\w+)"', row))}


print("--- nothing connected ---")
found = links(admin)
check(len(found) == 5 and not any(found.values()), f"no links without a connected app ({found})")

print("--- each title to its app ---")
connect_radarr()
connect_sonarr()
found = links(admin)
check(found["m1"] == ["http://radarr.test/movie/603"], f"a movie leads to Radarr by its TMDB id ({found['m1']})")
check(found["e1"] == ["http://sonarr.test/series/game-of-thrones"], f"an episode to its series in Sonarr ({found['e1']})")
check(found["m2"] == [], f"a movie missing from Radarr's last list has no link ({found['m2']})")
check(found["e2"] == [] and found["m3"] == [], "neither has a series without a slug and a movie without an id")
connect_seerr()
found = links(admin)
check(found["m1"][1:] == ["http://seerr.test/movie/603"] and found["e1"][1:] == ["http://seerr.test/tv/1399"]
      and found["m2"] == ["http://seerr.test/movie/604"] and found["m3"] == [], f"Seerr has a page for everything with a TMDB id ({found})")

print("--- who gets them ---")
page = reader.get("/video/insights").text
check("m1" in links(reader) and ".test/" not in page, "a reader sees the card, without the addresses of the apps")

print("--- the address for the browser ---")
db.set_setting("arr_radarr_url", "http://name:secret@radarr.test/radarr/")
check(links(admin)["m1"][0] == "http://radarr.test/radarr/movie/603", f"no password in a link, the path stays ({links(admin)['m1']})")
db.set_setting("arr_radarr_url", "http://radarr.test")


def save(app: str, **data: str):
    response = admin.post(f"/settings/arr/{app}", data={"enabled": "1", "url": f"http://{app}.test", "action": "save", **data})
    db.forget_settings()
    return response.text


save("radarr", web_field="1", web="192.168.1.5:7878/")
check(links(admin)["m1"][0] == "http://192.168.1.5:7878/movie/603", f"the saved one is used ({links(admin)['m1']})")
save("radarr")
check(db.get_setting("arr_radarr_web") == "http://192.168.1.5:7878", "a form without the field keeps it")
html = save("radarr", web_field="1", web="javascript://alert(1)")
check(db.get_setting("arr_radarr_web") == "http://192.168.1.5:7878" and "must start with http" in html
      and 'value="javascript://alert(1)"' in html, "a wrong one is refused, said and stays in the form")
save("radarr", web_field="1", web="")
check(links(admin)["m1"][0] == "http://radarr.test/movie/603", "emptied = the app's own address again")
save("sonarr", web_field="1", web="https://sonarr.example.org/tv")
check(links(admin)["e1"][0] == "https://sonarr.example.org/tv/series/game-of-thrones", "Sonarr has its own, with a path")
form = admin.get("/settings?section=arr").text
check(form.count('name="web"') == 2, f"only Sonarr and Radarr have the field ({form.count('name=' + chr(34) + 'web' + chr(34))})")

print("--- the cards of barely watched titles and of duplicates ---")
with db.connect() as conn:
    conn.executemany(
        "INSERT INTO items (id, name, type, library_id, is_missing, size_bytes, production_year, tmdb_id, series_id, series_name)"
        " VALUES (?, ?, ?, 'lib', 0, 9000000000, ?, ?, ?, ?)",
        [("big", "Big pilot", "Episode", 2001, "1399", "ser1", "Thrones"),
         ("d1", "Same", "Movie", 2000, "603", None, None), ("d2", "Same", "Movie", 2000, "603", None, None),
         ("d3", "Namesakes", "Movie", 1999, "603", None, None), ("d4", "Namesakes", "Movie", 1999, "604", None, None)])
save("sonarr", web_field="1", web="")
CARDS = ("insight_unused", "insight_large", "insight_duplicates")


def card_links(client, key: str) -> dict[str, list[str]]:
    """{the title's first link in the row: the addresses out} of one card."""
    db.forget_settings()
    html = card_html(client.get("/video/insights").text, key)
    return {m.group(1): re.findall(r'href="(https?://[^"]+)"', row)
            for row in html.split("<tr")[1:] if (m := re.search(r'href="/item/(\w+)"', row))}


large, doubles = card_links(admin, "insight_large"), card_links(admin, "insight_duplicates")
check(large["big"] == ["http://sonarr.test/series/game-of-thrones", "http://seerr.test/tv/1399"], f"barely watched: the series ({large['big']})")
check(doubles["d1"] == ["http://radarr.test/movie/603", "http://seerr.test/movie/603"], f"two copies of one movie share its links ({doubles['d1']})")
check(doubles["d3"] == ["http://radarr.test/movie/603", "http://seerr.test/movie/603", "http://seerr.test/movie/604"],
      f"two movies of one name have each their own ({doubles['d3']})")
check(all(card_links(reader, key) and not any(card_links(reader, key).values()) for key in CARDS), "a reader sees the three cards without links")

print("--- the detail pages ---")


def page_links(client, path: str) -> list[str]:
    db.forget_settings()
    response = client.get(path)
    check(response.status_code == 200, f"{path} opens ({response.status_code})")
    return re.findall(r'href="(https?://[^"/]+\.test/[^"]+)"', response.text)


SERIES, MOVIE = ["http://sonarr.test/series/game-of-thrones", "http://seerr.test/tv/1399"], ["http://radarr.test/movie/603", "http://seerr.test/movie/603"]
DETAILS = {"/series/ser1": SERIES, "/item/e1": SERIES, "/item/m1": MOVIE, "/item/m2": ["http://seerr.test/movie/604"], "/item/m3": []}
for path, expected in DETAILS.items():
    check(page_links(admin, path) == expected, f"{path} leads to its apps ({expected})")
    check(page_links(reader, path) == [], "and a reader has no links there")

print("--- an app that is off has no links, whatever is stored of it ---")
HOSTS = {"arr_radarr": "radarr.test", "arr_sonarr": "sonarr.test", "seerr": "seerr.test"}
for app in ("radarr", "sonarr"):
    db.set_setting(f"arr_{app}_web", f"http://{app}.test")


def hosts() -> set[str]:
    cards = {url.split("/")[2] for key in CARDS for urls in card_links(admin, key).values() for url in urls}
    details = {url.split("/")[2] for path in DETAILS for url in page_links(admin, path)}
    check(cards == details, f"the cards and the detail pages agree ({cards}, {details})")
    return cards


check(hosts() == set(HOSTS.values()), f"all three are on ({hosts()})")
for prefix, host in HOSTS.items():
    for name in ("enabled", "url", "api_key"):
        kept = db.get_setting(f"{prefix}_{name}", "")
        db.set_setting(f"{prefix}_{name}", "")
        found = hosts()
        check(found == set(HOSTS.values()) - {host}, f"{prefix} without `{name}`: only its links are gone ({found})")
        db.set_setting(f"{prefix}_{name}", kept)
check("Open in" in admin.get("/video/insights").text, "with an app the page has the column and the lines")
for prefix in HOSTS:
    db.set_setting(f"{prefix}_enabled", "")
db.forget_settings()
page = admin.get("/video/insights").text
check(all("Open in" not in admin.get(path).text and not page_links(admin, path) for path in DETAILS), "nor anything on the detail pages")
check("Open in" not in page and ".test/" not in page and hosts() == set(), "without any app neither the column nor the line is there")

print("--- the slug ---")
row = sonarr_titles.title_rows([{"id": 7, "title": "Dark", "titleSlug": "dark"}, {"id": 8, "title": "Old"}])
check([r["slug"] for r in row] == ["dark", ""], f"read from the list of series ({row})")
sonarr_titles._store(row)
check(db.query_value("SELECT slug FROM sonarr_title WHERE title_id = 7") == "dark", "and stored")
with db.connect() as conn:
    conn.execute("ALTER TABLE sonarr_title DROP COLUMN slug")
db.init_db()
check(db.query_value("SELECT slug FROM sonarr_title WHERE title_id = 7") == "", "a database from an older version gets the column")

print()
print("DONE - failures:", failures)
sys.exit(1 if failures else 0)
