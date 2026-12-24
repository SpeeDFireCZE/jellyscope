# -*- coding: utf-8 -*-
r"""What the pages claim about languages, titles, the map and music holds on odd libraries and histories.

Each check is a claim somebody read on a page and that was not so (the audit of 22 Dec 2026, area A6): a track whose
language nobody filled in counted as another language, a film an import had watched whole stood among the abandoned, the
album played every day among what nobody listens to, because its files had been renamed.

Run:
    .venv/bin/python tests/test_reader_truth.py
"""
from __future__ import annotations

import asyncio
import html
import os
import re
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))
sys.path.insert(0, str(PROJECT / "tests"))

_tmp = tempfile.mkdtemp()
os.environ["JELLYFIN_URL"] = "http://127.0.0.1:1"
os.environ["JELLYFIN_API_KEY"] = "test-key"
os.environ["JELLYSCOPE_HOME"] = _tmp
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "reader-truth.db")
os.environ["SECRET_KEY"] = "test-key-reader-truth-long-enough"
os.environ["JELLYSCOPE_DEMO"] = "0"

import _jellyfin  # noqa: E402
import httpx  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from jellyscope import accounts, books, cards_music, charts, collector, content_kinds, db, detailed_map, formatting, geoip, i18n  # noqa: E402
from jellyscope import importers, insights, langstats, languages, map_clusters, music, stats  # noqa: E402
from jellyscope.stats.music_library import album_detail  # noqa: E402
from jellyscope.web import app  # noqa: E402

failures = 0


def check(condition: bool, label: str) -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label}")
    if not condition:
        failures += 1


def ago(days: float) -> str:
    return (datetime.now(UTC) - timedelta(days=days)).strftime(db.TIME_FORMAT)


def insert(table: str, **row: object) -> None:
    with db.connect() as conn:
        conn.execute(f"INSERT INTO {table} ({', '.join(row)}) VALUES ({', '.join('?' for _ in row)})", tuple(row.values()))


def item(item_id: str, **more: object) -> None:
    insert("items", **{"id": item_id, "name": item_id, "type": "Movie", "library_id": "lib", "is_missing": 0, "size_bytes": 10 ** 9, "runtime_ticks": 100 * MINUTE,
                       "date_created": "2020-01-01 00:00:00", **more})


_number = 0


def play(item_id: str, days: float, seconds: int, **more: object) -> None:
    global _number
    _number += 1
    insert("playback", **{"session_key": f"s{_number}", "user_id": "u1", "user_name": "Jana", "item_id": item_id, "item_name": item_id, "item_type": "Movie",
                          "started_at": ago(days), "last_seen_at": ago(days), "ended_at": ago(days), "watched_seconds": seconds, "is_active": 0,
                          "play_method": "DirectPlay", **more})


def clean() -> None:
    with db.connect() as conn:
        for table in ("playback", "items", "music_track", "music_album", "music_artist", "book"):
            conn.execute(f"DELETE FROM {table}")
    for key in (langstats.PREFERRED_SETTING, "music_full_pass", "books_full_pass"):
        db.set_setting(key, "")


def text_of(page: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<svg.*?</svg>|<[^>]+>", " ", page, flags=re.S)))


MINUTE = 60 * 10_000_000
db.init_db()
accounts.create("admin", "secretpass1", is_admin=True)
insert("libraries", id="lib", name="Films", collection_type="movies")
insert("users", id="u1", name="Jana")
www = TestClient(app)
www.post("/login", data={"username": "admin", "password": "secretpass1"})


print("--- A) languages: what nobody filled in is not another language ---")
for name, codes, hours, spoken in (("Kolja", "und", 4, "und"), ("Matrix", "en", 2, "en"), ("Pelisky", "cs", 2, "cs"), ("Dub", "cs,und", 0, "")):
    item(name, audio_languages=codes)
    if hours:
        play(name, 2, hours * 3600, audio_language=spoken)
known = langstats.coverage()
check((known["items_with_languages"], known["plays_with_language"]) == (3, 2) and known["items_with_languages"] + langstats.undefined_language_items() == 4,
      f"titles and plays with a known language: those with none are not among them ({known})")
dubbing = {row["label"]: round(row["hours"], 2) for row in langstats.dubbed_vs_original(30, "cs")}
check(dubbing == {"Czech – no other option": 2.0, "A language other than Czech": 2.0},
      f"four hours nobody knows the language of are not hours in another language ({dubbing})")
missing = langstats.missing_preferred(30, "cs")
check([row["label"] for row in missing["rows"]] == ["Matrix"] and missing["total"] == 1,
      f"a film whose language nobody knows is not said to lack the Czech track ({[row['label'] for row in missing['rows']]}, {missing['total']})")
item("Part 1", type="Episode", series_id="s", series_name="Serie", audio_languages="en")
item("Part 2", type="Episode", series_id="s", series_name="Serie", audio_languages="und")
play("Part 1", 2, 3000, audio_language="en", item_type="Episode")
rows = {row["detail_url"] for row in langstats.missing_preferred(30, "cs")["rows"]}
check("/item/Part 1" in rows and "/series/s" not in rows, f"a series with an episode nobody knows the language of does not lack the track whole ({rows})")
labels = [row["label"] for row in langstats.all_combinations()]
check(len(labels) == len(set(labels)) and "CS + Not specified" in labels, f"a dub beside an undescribed track is its own combination, not a second CS ({labels})")
check(languages.combination_label("cs,de,en,fr,pl") == "CS + DE + EN + FR + other"
      and "CS + DE + EN + FR + PL" in (item("Many", audio_languages="cs,de,en,fr,pl") or [row["label"] for row in langstats.all_combinations()]),
      "the window with all the combinations names them whole")

clean()
item("Both", audio_languages="cs,en", subtitle_languages="en", path="/films/one folder/both.mkv")
item("Czech", audio_languages="cs")
item("English", audio_languages="en", subtitle_languages="cs,en")
item("Silent", audio_languages="und", path="/films/another folder/silent.mkv")
item("Nobody saw", audio_languages="fr")
for name, hours, spoken, written in (("Both", 1, "cs", None), ("Czech", 2, "cs", None), ("Silent", 4, "und", "cs"), ("English", 1, "en", None)):
    play(name, 1, hours * 3600, audio_language=spoken, subtitle_language=written)
play("English", 1, 200, audio_language="en")                                               # over in three minutes: its language is not settled
colours = langstats.colour_map()
watched = langstats.watched_languages(30, colours)
check({row["code"]: row["hours"] for row in watched["rows"]} == {"und": 4, "cs": 3, "en": 1}, f"three minutes have no language yet ({[(r['code'], r['hours']) for r in watched['rows']]})")
check(all(row["slot"] == colours[row["code"]] for row in watched["rows"]) and sorted(colours.values()) == [1, 2, 3, 4] and "fr" in colours,
      f"every language has its colour, one nobody watched in too ({colours})")
check(langstats.watched_languages(30, colours)["second_name"] == "Czech" and langstats.preferred_language() == "en",
      f"the second language of the main number is a language, not the unknown ({watched['second_name']})")
check([round(row["hours"], 1) for row in langstats.dubbed_vs_original(30, "cs")] == [1.0, 2.0, 1.0], "in Czech with a choice, in Czech without one, in another")
subtitles = langstats.subtitle_usage(30)
check((subtitles["with_hours"], subtitles["without_hours"], subtitles["percent"]) == (4, 4, 50), f"with subtitles and without them ({subtitles})")
missing = {row["label"]: row["has_preferred_subtitles"] for row in langstats.missing_preferred(30, "cs")["rows"]}
missing_in_french = {row["label"]: row["has_preferred_subtitles"] for row in langstats.missing_preferred(30, "fr")["rows"]}
check(missing == {"English": True} and missing_in_french == {"Both": False, "Czech": False, "English": False}, f"the subtitles in the language are there or not ({missing}, {missing_in_french})")
check([row["id"] for row in langstats.undefined_language_files(10, 0, "another folder")] == ["Silent"] and not langstats.undefined_language_files(10, 0, "one folder"),
      "the files without a language are found by their folder")
db.set_setting(langstats.PREFERRED_SETTING, "hu")
check(langstats.preferred_language() == "en", "a chosen language that left the library does not make a page of zeros")

print()
print("--- B) the preferred language nobody has chosen ---")
clean()
for number in range(5):
    item(f"F{number}", audio_languages="de")
item("One", audio_languages="cs,en")
play("F1", 2, 3600, audio_language="de")
check(langstats.preferred_language() == "en", f"the server's language, when the library has it ({langstats.preferred_language()})")
with db.connect() as conn:
    conn.execute("UPDATE items SET audio_languages = 'cs' WHERE id = 'One'")
check(langstats.preferred_language() == "de", f"otherwise the one most titles have, not Czech ({langstats.preferred_language()})")
page = www.get("/video/languages?days=30").text
check("Share of German in watched time 100.0 %" in text_of(page) and re.search(r'<option value="de"\s+selected>', page) is not None,
      "the main number of the page is about it and it is the chosen one in the list")
db.set_setting(langstats.PREFERRED_SETTING, "cs")
check(langstats.preferred_language() == "cs", "a choice holds")
clean()
check(langstats.preferred_language() == "en", "an empty library: the server's language")

print()
print("--- C) the colour of the ninth language ---")
codes = ["en", "cs", "de", "fr", "es", "it", "pl", "ja", "ko", "hi"]
for number, code in enumerate(codes):
    item(code, audio_languages=code)
    play(code, 200, (20 - number) * 3600, audio_language=code)
for code in ("sv", "da", "fi", "tr"):
    item(code, audio_languages=code)                                                       # nobody watched in these
play("hi", 2, 1800, audio_language="hi")
play("en", 2, 1200, audio_language="en")
bar = re.findall(r'background: ([^;]*); color', charts.stacked_bar(langstats.watched_languages(30, langstats.colour_map())["rows"]))
check(len(bar) == 2 and len(set(bar)) == 2, f"a language past the eighth does not get the colour of another one in the bar ({bar})")
page = www.get("/video/languages?days=365").text
check(all(f">{languages.display(code)}<" in page.split("Languages in the library")[1] for code in (*codes, "sv", "da", "fi", "tr")),
      "the languages of the library are all there, not the first twelve")

print()
print("--- D) a language from a file's name ---")
for name, sound in (("LA CASA DE PAPEL.S01E01.1080p.mkv", []), ("CIDADE DE DEUS 2002.mkv", []), ("Spa Night (2016).mkv", []), ("Fra Diavolo (1933).mkv", []),
                    ("PT 109.mkv", []), ("PELISKY CZ.avi", ["cs"]), ("VLADCE PRSTENU ENG CZ.avi", ["en", "cs"]),
                    ("LA CASA DE PAPEL.S01E01.ES.EN.mkv", ["es", "en"]), ("Film CZ (2004).mkv", ["cs"]), ("Film ENG 2004.mkv", ["en"]), ("Film.2004.ita.cz.mkv", ["it", "cs"])):
    found = languages.from_name(name)["audio"]
    check(found == sound, f"{name}: {found}")

check(all(languages.normalize(one) == languages.normalize(other) != one for one, other in (
      ("ice", "isl"), ("alb", "sqi"), ("arm", "hye"), ("baq", "eus"), ("bur", "mya"), ("geo", "kat"), ("mac", "mkd"), ("may", "msa"), ("mao", "mri"), ("tib", "bod"), ("wel", "cym"),
      ("nob", "nno"))), "a language with two codes in ISO 639-2 is one language (MKV has one of them, MP4 the other)")
clean()
item("Old codes", audio_languages="cs,ice", subtitle_languages="tam,und", default_audio_language="ice")
insert("item_streams", item_id="Old codes", stream_index=1, type="Audio", language="ice")
play("Old codes", 1, 3600, audio_language="ice", subtitle_language="tam")
play("Old codes", 2, 3600, audio_language="", subtitle_language=None)
changed = asyncio.run(importers.tidy_data())["languages"]            # a step of the nightly tidy
stored = db.query_one("SELECT audio_languages, subtitle_languages, default_audio_language FROM items") or {}
check(tuple(stored.values()) == ("cs,is", "ta,und", "is") and db.query_value("SELECT language FROM item_streams WHERE item_id = 'Old codes'") == "is"
      and [tuple(row.values()) for row in db.query_all("SELECT audio_language, subtitle_language FROM playback ORDER BY id")] == [("is", "ta"), ("", None)],
      f"what was stored before under the other code has today's, nothing else changes ({stored})")
check(changed == 6 and importers.unify_languages() == 0 and languages.display("is") == "Icelandic" and i18n.translate("Tamil", "cs") == "Tamilština", f"once, and it has a name ({changed})")

print()
print("--- E) insights ---")
clean()
item("Seen whole")
play("Seen whole", 200, 6000, session_key="import:1")                                       # an import has no position
play("Seen whole", 1, 180, position_ticks=3 * MINUTE)
item("Rewound")
play("Rewound", 3, 5900, position_ticks=MINUTE // 2)
item("A third")
play("A third", 3, 1800, position_ticks=30 * MINUTE)
item("Given up")
play("Given up", 3, 300, position_ticks=5 * MINUTE)
item("A minute")
play("A minute", 3, 60)
item("Gone", is_missing=1, size_bytes=9 * 10 ** 9)
item("Big", size_bytes=20 * 1024 ** 3)
for number in range(3):
    play("Big", number + 1, 3600, position_ticks=60 * MINUTE)
for number in (1, 2):
    item(f"Part {number}", type="Episode", series_name="Planet", parent_index_number=0, index_number=number, size_bytes=(20 + number) * 1024 ** 3)
abandoned = [row["label"] for row in insights.never_finished(365)]
check(abandoned == ["Given up"], f"abandoned: nobody got past 15 % - by the position or by the time watched ({abandoned})")
dead = insights.dead_storage(days=30)
check([row["id"] for row in dead["rows"]] == ["Part 2", "Part 1", "A minute"] and dead["item_count"] == 3,
      f"unused: the largest first, a minute is no watching, a gone file takes no space ({[row['id'] for row in dead['rows']]})")
dead = insights.dead_storage(days=30), insights.dead_storage(days=365)
check([row.get("history_complete") for row in dead] == [True, False] and str(dead[1].get("history_from"))[:10] == ago(200)[:10],
      "and it says since when the history tells, when the period begins before it")
least = {row["id"]: row for row in insights.least_played(30, 50)}
check(least["Seen whole"]["plays"] == 1 and least["Big"]["last_played"] == max(r["started_at"] for r in db.query_all("SELECT started_at FROM playback WHERE item_id = 'Big'")),
      "the least played: the last play is the last one")
for name, year in (("Solaris", 1972), ("Solaris", 2002), ("Dune", 2021), ("dune ", 2021)):
    item(f"{name}{year}", name=name, production_year=year, size_bytes=1)
check([(row["key_name"], row["copies"]) for row in insights.duplicate_candidates()] == [("dune", 2)], "a remake is no duplicate")
large = [row.get("name") for row in insights.oversized_rarely_watched(30)]
check(large == ["Part 2", "Part 1"], f"large and barely watched: not what was watched three times ({large})")
card = www.get("/video/insights?days=365").text.split("Takes a lot of space, barely watched")[1].split("</table>")[0]
check("Planet S00E01 – Part 1" in text_of(card) and "Planet S00E02 – Part 2" in text_of(card), "the episodes of one series are told apart, a special too")
item("No size of the picture", width=None, height=None, bitrate=8_000_000)
play("No size of the picture", 1, 3600)
item("Small", width=640, height=480, bitrate=8_000_000)
play("Small", 1, 3600)
weak = [row["label"] for row in insights.upgrade_candidates(30)]
check(weak == ["Small"], f"weak quality: not what nobody measured ({weak})")
for hw, speed in ((None, 24), ("none", 23), ("none", 20), ("qsv", 60)):
    play("Small", 1, 600, play_method="Transcode", transcode_hw=hw, transcode_fps_sum=speed * 10, transcode_fps_samples=10, video_fps=24)
speed = insights.transcode_speeds(30)
check([(group["hw"], group["playbacks"]) for group in speed["by_hw"]] == [("", 3), ("qsv", 1)] and speed["too_slow"] == 1,
      f'"none" is the processor; a frame less than the video is no stutter ({[(g["hw"], g["playbacks"]) for g in speed["by_hw"]]}, {speed["too_slow"]})')
stream = collector._describe_stream({"TranscodingInfo": {"HardwareAccelerationType": "none"}}, {})
check(stream["hw"] is None and collector._describe_stream({"TranscodingInfo": {"HardwareAccelerationType": "qsv"}}, {})["hw"] == "qsv", "and the collector keeps it so")
clean()
item("Waiting")
check(insights.dead_storage(days=365).get("history_complete") is False and "Nothing has been recorded yet" in www.get("/video/insights?days=365").text,
      "without any history the card says so")

print()
print("--- F) numbers and charts ---")
check(formatting.bytes_human(-2 * 1024 ** 4) == "-2.0 TB" and formatting.bytes_human(0) == "-", "a library that got smaller added less than nothing")
bar = html.unescape(charts.stacked_bar([{"label": "4K", "value": 3 * 1024 ** 4, "slot": 1}], unit="B"))
check("4K: 3.0 TB (100 %)" in bar, "a size in a bubble is a size, not thirteen digits")
check(formatting.datetime_human("2026-12-01T10:00:00.1234567+02:00") == formatting.datetime_human("2026-12-01T08:00:00Z"), "a time with seven decimal places keeps its zone")
check(formatting.relative_human(ago(13 / 24)) == "13 h ago", "thirteen hours are hours")
db.set_setting("ui_exact_time", "1")
donut = charts.donut_chart([{"label": "A", "value": 10.4}, {"label": "B", "value": 2.2}])
db.set_setting("ui_exact_time", "0")
check(">12:36<" in donut and len(set(re.findall(r'stroke-dashoffset="([^"]+)"', donut))) == 2, "the middle of the ring in the notation of its parts, and one part after the other")
days = [{"day": f"d{number}", "hours": 1.0 + (number == 1001) * 9} for number in range(1825)]
small = charts.sparkline(days)
check(small.count('class="chart-hit"') <= 200 and "d1001 · 10 h" in small, f"five years under the main number: at most 200 hover areas, the peak among them ({small.count('chart-hit')})")
big = charts.area_chart_multi(days, "day", [{"key": "hours", "label": "All", "slot": 1}])
check(big.count('class="chart-hit"') <= 200 and "d1001 · All: 10 h" in big, "and the big chart the same: an area over several days shows the highest")
curve = charts.area_chart_multi([{"day": "a", "x": 1}, {"day": "b", "x": 5}], "day", [{"key": "x", "label": "Movies", "slot": 1}])
grid = [[0.0] * 24 for _ in range(7)]
grid[6][20], grid[0][3] = 12.0, 1.0
check('aria-label="Trend over time, 1 series. Highest: Movies 5 h (b)"' in curve and 'aria-label="Highest: Sun 20:00 - 12 h"' in charts.heatmap(grid),
      "a chart tells a screen reader its highest point")
check([charts.heatmap(grid).count(colour) for colour in ("--seq-650", "--seq-250")] == [1, 1], "the busiest hour has the deepest colour, a quiet one the palest")
db.set_setting("ui_language", "cs")
play("Waiting", 1, 3600, bitrate=12_345_678)
network = www.get("/network?days=30").text
check(re.search(r"\d\.\d+ Mbit/s", text_of(network)) is None and "12,3 Mbit/s" in text_of(network), "the Network's numbers with a decimal comma in Czech")
check("1 stream teče" in i18n.translate_plural("{n} streams flowing", 1, "cs") and "3 streamy tečou" == i18n.translate_plural("{n} streams flowing", 3, "cs"), "and streams by their count")
db.set_setting("ui_language", "en")
token = i18n.set_account_language("xx")
check(i18n.current_language() == "en", "an account whose language is no more reads the server's")
i18n.reset_account_language(token)
with tempfile.TemporaryDirectory() as folder:
    (Path(folder) / "pt_BR.json").write_text('{"Overview": "Visão geral"}', encoding="utf-8")
    check(list(i18n._load_folder(Path(folder))) == ["pt-br"], "a translation named pt_BR.json is the language pt-br, as the page's scripts need it")

print()
print("--- G) the map ---")
with db.connect() as conn:
    conn.execute("UPDATE playback SET remote_address = '100.64.1.2'")
geoip.database_path().write_bytes(b"half a database")
geoip.forget()
network = text_of(www.get("/network?days=30").text)
check("The database is ready" not in network and "Download the GeoLite2 database" in network, "a damaged database is not ready, it is to be downloaded")
real_open, real_opened = geoip._open, geoip.is_available
geoip._open, geoip.is_available = lambda: type("Reader", (), {"get": lambda self, address: {"country": {"names": {"en": "Czechia"}}}})(), lambda: True
check(geoip.lookup("203.0.113.1") is None, "an address with a country and no point is no place on the map")
geoip._open = lambda: type("Reader", (), {"get": lambda self, address: {"registered_country": {"names": {"en": "Czechia"}}, "location": {"latitude": 50, "longitude": 14}}})()
check((geoip.lookup("203.0.113.2") or {}).get("country") == "Czechia", "an address registered in a country, without one of its own (a satellite), is named by it")
geoip._open, geoip.is_available = lambda: type("Reader", (), {"get": lambda self, address: None})(), lambda: True
network = text_of(www.get("/network?days=30").text)
geoip._open, geoip.is_available = real_open, real_opened
check("nothing in this period came from an address it can place" in network and "everything came from the home network" not in network,
      "an address the database does not know is not called the home network")

row = [{"lat": 0.0, "lon": lon, "seconds": seconds, "plays": 1, "byte_count": 0, "viewers": {name}, "description": name}
       for lon, seconds, name in ((0, 400, "A"), (7, 300, "B"), (14, 200, "C"))]
seen = map_clusters.clusters(row)[0]["clusters"]
check([cluster["places"] for cluster in seen] == [2, 1] and round(seen[0]["x"], 2) == 183.0,
      f"places in a row are not one cluster over half the map, and its dot lies nearer to where more was watched ({[(c['places'], c['x']) for c in seen]})")
radii = [float(r) for r in re.findall(r'class="map-point"[^>]* r="([\d.]+)"', charts.world_map([{**row[0], "seconds": 400}, {**row[1], "seconds": 100, "lon": 90.0}]))]
check(len(radii) == 2 and abs((radii[1] - 1.2 * 2.2) / (radii[0] - 1.2 * 2.2) - 0.5) < 0.01, f"a dot of a quarter of the time has half the radius: its area says how much ({radii})")
land, lake = ([[low, low], [high, low], [high, high], [low, high], [low, low]] for low, high in ((1, 9), (3, 6)))
tiles: dict = {}
detailed_map.process({"features": [{"geometry": {"type": "Polygon", "coordinates": [land, lake]}}]}, "land", detailed_map.FILES[0][2], tiles)
coarse = [layers["land"] for (detail, _, _), layers in tiles.items() if detail == 1]
check(len(coarse) == 1 and "".join(coarse[0]).count("M") == 2, "a lake in the land stays a hole of the detailed map")
detailed_map._save({(1, 0, 0): {"land": ["M0,0Z"]}})
detailed_map._save(tiles)
check(detailed_map.tile(1, 0, 0) is None and db.query_value("SELECT COUNT(*) FROM detailed_map_tile") == len(tiles), "a newer map replaces the older one whole")
detailed_map.delete()


async def _mirror(request: httpx.Request) -> httpx.Response:
    async def endless():
        while True:
            yield b"x" * 65536
            await asyncio.sleep(0.01)
    if request.url.host == "api.github.com":
        return httpx.Response(200, json={"assets": [{"name": geoip.FILE_NAME, "digest": "sha256:" + "0" * 64, "browser_download_url": geoip.DOWNLOAD_PREFIX + "x/" + geoip.FILE_NAME}]})
    return httpx.Response(200, content=endless())


class _Mirror(httpx.AsyncClient):
    def __init__(self, *arguments, **named) -> None:
        super().__init__(*arguments, **{**named, "transport": httpx.MockTransport(_mirror)})


async def stopped() -> None:
    task = asyncio.create_task(geoip.download())
    await asyncio.sleep(0.3)
    task.cancel()
    await asyncio.wait([task])

_real_client, httpx.AsyncClient = httpx.AsyncClient, _Mirror                                # type: ignore[misc]
try:
    asyncio.run(stopped())
finally:
    httpx.AsyncClient = _real_client                                                        # type: ignore[misc]
check(not [p.name for p in geoip.database_path().parent.iterdir() if p.name.endswith(".part")], "a download the application ended leaves nothing behind")

print()
print("--- H) music and books that moved or came back ---")
clean()
db.set_settings({"jellyfin_url": "http://jellyfin.test", "jellyfin_api_key": "key"})
jellyfin = _jellyfin.Jellyfin().install()
ARTIST = {"Id": "band", "Name": "Band"}


def music_library(prefix: str, codec: str = "mp3", albums: tuple[str, ...] = ("First", "Second"), added: str = "2024-01-01T00:00:00Z") -> list[dict]:
    found: list[dict] = [{**ARTIST, "Type": "MusicArtist"}]
    for name in albums:
        album = f"{prefix}-{name}"
        found.append({"Id": album, "Name": name, "Type": "MusicAlbum", "AlbumArtist": "Band", "AlbumArtists": [ARTIST], "DateCreated": added})
        found += [{"Id": f"{album}-{n}-{codec}", "Name": f"{name} {n}", "Type": "Audio", "Album": name, "AlbumId": album, "ArtistItems": [ARTIST], "IndexNumber": n,
                   "ParentIndexNumber": 1, "RunTimeTicks": 200 * 10_000_000, "DateCreated": added,
                   "MediaSources": [{"Path": f"/m/{album}-{n}.{codec}", "Size": 1, "MediaStreams": [{"Type": "Audio", "Codec": codec}]}]} for n in (1, 2, 3)]
    return found


jellyfin.library("m", "Music", "music", music_library("old"))
asyncio.run(music.synchronize())
db.set_setting("music_full_pass", (datetime.now(UTC) - timedelta(hours=23, minutes=58)).strftime(db.TIME_FORMAT))
check(music.sync.KIND.full_pass_due(), "the daily full pass comes every day, though today's run started two minutes earlier than yesterday's")
for day in range(1, 11):
    for n in (1, 2, 3):
        play(f"old-First-{n}-mp3", day, 200, item_type="Audio")
old_copy = music_library("copied", albums=("Copied",))                                       # an album copied with the times of its files kept
for entry in old_copy:
    entry["DateCreated"], entry["_saved"] = "2010-01-01T00:00:00Z", datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S")
filler = {**music_library("old")[2], "Album": "Filler", "AlbumId": "filler", "DateCreated": "2023-01-01T00:00:00Z"}
jellyfin.library("m", "Music", "music", [*music_library("old"), *old_copy[1:], *({**filler, "Id": f"filler{n}", "Name": f"Filler {n}"} for n in range(250))])
asyncio.run(music.synchronize(full=True))
with db.connect() as conn:
    conn.execute("DELETE FROM music_track WHERE album = 'Copied'")                          # the state before the album was copied
asyncio.run(music.synchronize(full=False))
check(db.query_value("SELECT COUNT(*) FROM music_track WHERE album = 'Copied'") == 3, "an album copied with its old times comes with the hourly run, behind a page where everything is known")
jellyfin.library("m", "Music", "music", music_library("old", "flac", added="2026-12-01T00:00:00Z"))      # a better copy of every song, the folders stay
for _ in range(2):
    asyncio.run(music.synchronize(full=True))
play("old-First-1-flac", 0.5, 200, item_type="Audio")
tracks = [(row["name"], row["plays"]) for row in stats.music_tracks(stats.music_analysis(30))]
check(tracks == [("First 1", 11), ("First 2", 10), ("First 3", 10)], f"songs with a better file keep their listening ({tracks})")
check(len((album_detail("old-First") or {})["tracks"]) == 3, "and the album has each of them once")
past = [(row["added"], row["gone"]) for row in content_kinds.history() if row["path"].endswith(".flac")]
check(past == [("2024-01-01", "")] * 6, f"and in the curve of the library's growth they are since the first file came ({past})")
play("A film", 300, 6000)
whole = cards_music.music_period(stats.whole_history_period())
check(whole.days <= 12, f"the whole history of music begins with its first listen, not with a film a year ago ({whole.days} days)")
jellyfin.library("m", "Music", "music", music_library("moved", "flac"))                     # the whole library on another disk
asyncio.run(music.synchronize(full=True))
check([row["name"] for row in stats.music_unplayed()] == ["Second"] and [(row["name"], row["plays"]) for row in stats.music_albums(stats.music_analysis(30))] == [("First", 31)],
      f"a library that moved keeps its listening: {[row['name'] for row in stats.music_unplayed()]} is what nobody listens to")
jellyfin.library("m", "Music", "music", music_library("moved", "flac", ("Second",)))        # deleted for good
asyncio.run(music.synchronize(full=True))
check([(row["name"], row["plays"]) for row in stats.music_albums(stats.music_analysis(30))] == [("First", 31)] and (album_detail("moved-First") or {})["album"]["missing"] == 1,
      "what is really gone keeps its row and its listening")
jellyfin.library("v", "Vinyl", "music", music_library("vinyl", "flac", ("First",)))
asyncio.run(music.synchronize(full=True))
check(db.query_value("SELECT COUNT(*) FROM playback WHERE item_id LIKE 'vinyl%'") == 0, "and a copy in another library is another song, as with films")
jellyfin.library("v", "Vinyl", "music", [])
UNTAGGED = [{"Id": f"rip-{folder}", "Name": "Track 01", "Type": "Audio", "RunTimeTicks": 200 * 10_000_000, "DateCreated": "2024-01-01T00:00:00Z",
             "MediaSources": [{"Path": f"/m/{folder}/Track 01.mp3", "Size": 1}]} for folder in ("a", "b")]
jellyfin.library("m", "Music", "music", UNTAGGED)
asyncio.run(music.synchronize(full=True))
play("rip-a", 1, 200, item_type="Audio")
jellyfin.library("m", "Music", "music", UNTAGGED[1:])
asyncio.run(music.synchronize(full=True))
check(db.query_value("SELECT item_id FROM playback WHERE item_id LIKE 'rip%'") == "rip-a", "a file without tags is not another one that is called Track 01 too")

clean()
COUNT = 2100                                                                                # more than Jellyfin is asked for by the time of saving
now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S")
songs = [{"Id": f"t{n}", "Name": f"Song {n}", "Type": "Audio", "DateCreated": "2024-01-01T00:00:00Z", "MediaSources": [{"Path": f"/m/{n}"}], "_saved": now} for n in range(COUNT)]
volumes = [{"Id": f"b{n}", "Name": f"Book {n}", "Type": "Book", "DateCreated": "2024-01-01T00:00:00Z", "Path": f"/b/{n}.epub", "_saved": now} for n in range(COUNT)]
for items_there in (True, False, True):
    jellyfin.library("m", "Music", "music", songs if items_there else [])
    jellyfin.library("b", "Books", "books", volumes if items_there else [])
    for kind in (music, books):
        asyncio.run(kind.synchronize(full=None if items_there else True))
back = [db.query_value(f"SELECT COUNT(*) FROM {table} WHERE missing = 0") for table in ("music_track", "book")]
check(back == [COUNT, COUNT], f"a disk that was away over the night: everything is back with the next run, not the newest page ({back})")

www.close()
print()
print("DONE - failures:", failures)
sys.exit(1 if failures else 0)
