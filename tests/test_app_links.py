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

from _apps import card_html, connect_radarr, connect_seerr, connect_sonarr, login, no_network, radarr_client, radarr_handler  # noqa: E402
from _package import substitute  # noqa: E402

from jellyscope import accounts, app_links, db  # noqa: E402
from jellyscope.arr import radarr, sonarr  # noqa: E402
from jellyscope.arr.radarr import titles as radarr_titles  # noqa: E402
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
    conn.executemany("INSERT INTO sonarr_title (title_id, name, jellyfin_ids, slug, synced_at) VALUES (?, ?, ?, ?, ?)",
                     [(1, "Thrones", "ser1", "game-of-thrones", NOW), (2, "No slug", "ser2", "", NOW)])

admin, reader = login("admin"), login("reader")


def links(client, card: str = "insight_unused") -> dict[str, list[str]]:
    """{the id of the first title in the row: the addresses of its links out} of one card of Insights."""
    db.forget_settings()
    html = card_html(client.get("/video/insights").text, card)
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

fresh = app_links.with_app_links([{"type": "Video", "tmdb_id": "603", "series_id": None}])[0]["app_links"]
check(fresh == [], f"a file Jellyfin has not filed yet is neither a movie nor a series ({fresh})")
unused = card_html(admin.get("/video/insights").text, "insight_unused")
cell = re.search(r'<td class="strong truncate" title="In Radarr">(.*?)</td>', unused, re.S)
check(cell and "http://radarr.test/movie/603" in cell.group(1) and "Open in" not in unused.split("<tbody>")[0],
      "the links stand under the title: in a column of their own they were beyond the edge of a phone")

print("--- a series in two libraries ---")
with db.connect() as conn:
    conn.executemany("INSERT INTO items (id, name, type, library_id, is_missing, size_bytes, tmdb_id, series_id, series_name)"
                     " VALUES (?, ?, 'Episode', 'lib', 0, 1000000000, ?, ?, ?)",
                     [("e3", "Pilot in 4K", "1399", "ser1b", "Thrones"), ("e4", "Without an id", None, "ser9", "Nobody knows")])
    conn.execute("UPDATE sonarr_title SET jellyfin_ids = 'ser1 ser1b' WHERE title_id = 1")      # as the sync pairs them (test_sonarr_titles.py)
    conn.execute("INSERT INTO sonarr_title (title_id, name, jellyfin_ids, slug, synced_at) VALUES (7, 'Gone', 'ser2', 'gone', ?)", (BEFORE,))
found = links(admin)
check(found["e3"] == found["e1"] and found["e3"][0] == "http://sonarr.test/series/game-of-thrones", f"both copies lead to its page ({found['e3']})")
check(found["e4"] == [] and found["e2"] == ["http://seerr.test/tv/1400"], "no id and a series Sonarr no longer has: no link to it")
with db.connect() as conn:
    conn.execute("DELETE FROM items WHERE id IN ('e3', 'e4')")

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
for wrong in ("javascript://alert(1)", "http://my server", "http://radarr.example.org:port"):
    html = save("radarr", web_field="1", web=wrong)
    check(db.get_setting("arr_radarr_web") == "http://192.168.1.5:7878" and "The address in the browser is not valid." in html
          and "The app address" not in html and f'value="{wrong}"' in html, f"a wrong one is refused, named and stays in the form ({wrong})")
save("radarr", web_field="1", web="")
check(links(admin)["m1"][0] == "http://radarr.test/movie/603", "emptied = the app's own address again")
unfaked = substitute(radarr, "RadarrClient", radarr_client(radarr_handler()))
admin.post("/settings/arr/radarr", data={"enabled": "1", "url": "http://radarr.test", "action": "test", "web_field": "1", "web": "http://typed.example.org"})
unfaked()
db.forget_settings()
form = admin.get("/settings?section=arr").text
check(db.get_setting("arr_radarr_web", "") == "" and 'value="http://typed.example.org"' in form, "Test connection keeps what was typed in the form and saves nothing")
save("radarr", web_field="1", web="")
save("sonarr", web_field="1", web="https://sonarr.example.org/tv")
check(links(admin)["e1"][0] == "https://sonarr.example.org/tv/series/game-of-thrones", "Sonarr has its own, with a path")
form = admin.get("/settings?section=arr").text
field = re.search(r'<label for="arr_radarr_web">.*?</div>', form, re.S).group(0)
check('placeholder="http://radarr.test"' in field and len(re.sub(r"<[^>]+>", " ", field).split()) < 25,
      f"the field says in one sentence what it is for, and shows the address that holds while it is empty ({field})")
fields = form.count('name="web"')
check(fields == 2, f"only Sonarr and Radarr have the field ({fields})")

print("--- the cards of barely watched titles and of duplicates ---")
with db.connect() as conn:
    conn.executemany(
        "INSERT INTO items (id, name, type, library_id, is_missing, size_bytes, production_year, tmdb_id, series_id, series_name, path)"
        " VALUES (?, ?, ?, 'lib', 0, 9000000000, ?, ?, ?, ?, ?)",
        [("big", "Big pilot", "Episode", 2001, "1399", "ser1", "Thrones", "/m/big.mkv"),
         ("d1", "Same", "Movie", 2000, "603", None, None, "/m/same-hd.mkv"), ("d2", "Same", "Movie", 2000, "603", None, None, "/m/same-4k.mkv"),
         ("d3", "Namesakes", "Movie", 1999, "603", None, None, "/m/one.mkv"), ("d4", "Namesakes", "Movie", 1999, "604", None, None, "/m/two.mkv"),
         ("d5", "Half known", "Movie", 1998, "603", None, None, "/m/known.mkv"), ("d6", "Half known", "Movie", 1998, None, None, None, "/m/unknown.mkv")])
save("sonarr", web_field="1", web="")
CARDS = ("insight_unused", "insight_large", "insight_duplicates")
large, doubles = links(admin, "insight_large"), links(admin, "insight_duplicates")
check(large["big"] == ["http://sonarr.test/series/game-of-thrones", "http://seerr.test/tv/1399"], f"barely watched: the series ({large['big']})")
check(doubles["d1"] == ["http://radarr.test/movie/603", "http://seerr.test/movie/603"], f"two copies of one movie share its links ({doubles['d1']})")
rows = card_html(admin.get("/video/insights").text, "insight_duplicates").split("<tr")
half = next(r for r in rows if "Half known" in r)
check(doubles["d5"] == doubles["d1"] and "Open in" in half and " open>" not in half, f"and a copy without an id does not take them from the title ({doubles['d5']})")
row = next(r for r in rows if "Namesakes" in r)
first, second = row.split('href="/item/d3">/m/one.mkv</a>')[1].split('href="/item/d4">/m/two.mkv</a>')
check("Open in" not in row and "http://radarr.test/movie/603" in first and "http://seerr.test/movie/604" in second and "/movie/604" not in first and "/movie/603" not in second
      and 'aria-label="Radarr: /m/one.mkv"' in first and '<details class="paths" open>' in row,
      "two movies of one name: each file has its own links beside its path, and the paths are open")
check(all(links(reader, key) and not any(links(reader, key).values()) for key in CARDS), "a reader sees the three cards without links")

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

print("--- the links themselves, the demo ---")
page = admin.get("/item/m1").text
outward = re.findall(r'<a href="http://[^"]+\.test/[^>]*>', page)
check(len(outward) == 2 and all('rel="noopener noreferrer"' in a and 'target="_blank"' in a for a in outward), f"the app does not learn where the click came from ({outward})")
real_config = app_links.load_config
app_links.load_config = lambda: type("Demo", (), {"demo_mode": True})()
demo = app_links.with_app_links([{"type": "Movie", "tmdb_id": "603", "series_id": None}])[0]["app_links"]
app_links.load_config = real_config
check(demo == [], f"the demo has none: its apps are made up ({demo})")

print("--- an app that is off has no links, whatever is stored of it ---")
HOSTS = {"arr_radarr": "radarr.test", "arr_sonarr": "sonarr.test", "seerr": "seerr.test"}
for app in ("radarr", "sonarr"):
    db.set_setting(f"arr_{app}_web", f"http://{app}.test")


def hosts() -> set[str]:
    cards = {url.split("/")[2] for key in CARDS for urls in links(admin, key).values() for url in urls}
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
check("Open in" in admin.get("/video/insights").text, "with an app the page has the lines")
for prefix in HOSTS:
    db.set_setting(f"{prefix}_enabled", "")
db.forget_settings()
page = admin.get("/video/insights").text
check(all("Open in" not in admin.get(path).text and not page_links(admin, path) for path in DETAILS), "nor anything on the detail pages")
check("Open in" not in page and ".test/" not in page and hosts() == set(), "without any app no line is there")

print("--- what has no page there ---")
film = {"name": "Film", "imdb_id": "", "added_at": None}
# Seen once when the clock ran ahead: what the last list does not have is gone, whatever its time says.
with db.connect() as conn:
    conn.execute("UPDATE radarr_title SET synced_at = '2099-01-01 00:00:00' WHERE tmdb_id = '604'")
radarr_titles._store([{**film, "title_id": 1, "tmdb_id": "603"}])
check(radarr.page_paths({"603", "604"}) == {"603": "/movie/603"}, f"only a movie of the last list has a page in Radarr ({radarr.page_paths({'603', '604'})})")
with db.connect() as conn:
    conn.execute("UPDATE radarr_title SET synced_at = ? WHERE tmdb_id = '603'", (NOW,))      # not in this very second
known = radarr.page_paths({"603"}), sonarr.page_paths({"ser1"})
radarr_titles._store([])
sonarr_titles._store([])
check(all(known) and not radarr.page_paths({"603"}) and not sonarr.page_paths({"ser1"}),
      f"an emptied app has no page for what it had before ({known})")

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
