# -*- coding: utf-8 -*-
r"""Dates by the language of the page: Settings -> Interface -> Dates (the owner's decision of 24 Dec 2026, off by default).

"1.8.2026" in an English page is 8 January to an American, and one page wrote "1.12.2026", "12-01" and "2026-12-01" for one day.

A) switched off (the default): every place writes to the letter what it always did, in every language;
B) switched on: one notation of a day everywhere, with the month's name where a number could be taken for a day;
   a language nobody listed writes 1.8.2026;
C) the pages: the period, the axis and the bubbles of a chart, the table under it, the history - and the network's curve,
   which is remembered for a minute, not in the language of whoever came first;
D) what a person types or the calendar writes into a period's field is understood, whatever the switch says;
E) the calendar in a real browser (needs Chrome);
F) the settings page saves it; no other place of the code writes a date by hand.

Run:
    .venv/bin/python tests/test_dates_by_language.py
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import tempfile
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))
sys.path.insert(0, str(PROJECT / "tests"))

_tmp = tempfile.mkdtemp()
os.environ["JELLYSCOPE_HOME"] = _tmp
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "dates.db")
os.environ["SECRET_KEY"] = "dates-by-language-key-0123456789abcdef"
os.environ["JELLYFIN_URL"] = "http://127.0.0.1:1"
os.environ["JELLYFIN_API_KEY"] = "test-key"
os.environ["JELLYSCOPE_DEMO"] = "0"

from fastapi.testclient import TestClient  # noqa: E402

from jellyscope import accounts, charts, db, formatting, i18n, stats, web  # noqa: E402
from jellyscope.web import periods  # noqa: E402

failures = 0


def check(condition: bool, label: str, detail: Any = "") -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label}{'' if condition else f' ({detail})'}")
    if not condition:
        failures += 1


db.init_db()
db.set_settings({"app_timezone": "Europe/Prague", "ui_language": "en"})
SWITCH = "ui_dates_by_language"


def switch(on: bool) -> None:
    db.set_setting(SWITCH, "1" if on else "0")


def in_language(language: str, function: Any, *arguments: Any) -> Any:
    token = i18n.set_account_language(language)
    try:
        return function(*arguments)
    finally:
        i18n.reset_account_language(token)


def written() -> list[str]:
    """One day and one moment as every place writes them: in a sentence, with the time, on an axis, in a bubble, in the
    network's labels."""
    chart = charts.area_chart_multi([{"day": "2026-08-01", "hours": 2.0}, {"day": "2026-08-02", "hours": 3.0}], "day", [{"key": "hours", "label": "h", "slot": 1}])
    axis = re.findall(r'class="axis-label">([^<]*)</text>', chart)
    return [formatting.date_human("2026-08-01"), formatting.datetime_human("2026-08-01 12:05:00"),
            formatting.local_datetime_human(datetime(2026, 8, 1, 14, 5)), next((a for a in axis if "8" in a or "Aug" in a or "ago" in a), str(axis)),
            "2026-08-02" if "2026-08-02" in chart else formatting.date_human("2026-08-02") if formatting.date_human("2026-08-02") in chart else "?",
            formatting.day_label(date(2026, 8, 1))]


print("--- A) switched off ---")
check(not formatting.dates_by_language(), "off by default")
AS_ALWAYS = ["1.8.2026", "01.08.2026 14:05", "01.08.2026 14:05", "08-01", "2026-08-02", "01.08."]
for language in ("en", "cs", "de", "es"):
    check(in_language(language, written) == AS_ALWAYS, f"{language}: to the letter as before", in_language(language, written))
check(formatting.date_human("") == formatting.date_human(None) == "" and formatting.date_human("nonsense") == ""
      and formatting.datetime_human("") == "-" and formatting.datetime_human("nonsense") == "nonsense", "what is no date stays as it was")

print("--- B) switched on ---")
switch(True)
NUMBERS = ["1.8.2026", "1.8.2026 14:05", "1.8.2026 14:05", "1.8.", "2.8.2026", "1.8."]
EXPECTED = {"cs": NUMBERS, "de": NUMBERS,
            "en": ["1 Aug 2026", "1 Aug 2026 14:05", "1 Aug 2026 14:05", "1 Aug", "2 Aug 2026", "1 Aug"],
            "es": ["1 ago 2026", "1 ago 2026 14:05", "1 ago 2026 14:05", "1 ago", "2 ago 2026", "1 ago"]}
for language, expected in EXPECTED.items():
    found = in_language(language, written)
    check(found == expected, f"{language}: {expected[0]}, {expected[3]}", found)
check(formatting.date_human("2026-08-01", "fr") == "1.8.2026", "a language nobody listed writes numbers", formatting.date_human("2026-08-01", "fr"))
check(in_language("cs", formatting.date_human, "2026-08-01", "en") == "1 Aug 2026"
      and in_language("cs", formatting.datetime_human, "2026-08-01 12:05:00", "en") == "1 Aug 2026 14:05",
      "a message for the server's language is not in the language of whoever clicked")
months = {in_language(language, formatting.date_human, f"2026-{month:02d}-28") for language in ("en", "es") for month in range(1, 13)}
check(len(months) >= 20 and all(re.fullmatch(r"28 \w{3,4} 2026", m) for m in months), "every month has its name", sorted(months))
check(formatting.date_human("") == "" and formatting.date_human("nonsense") == "" and formatting.datetime_human("nonsense") == "nonsense", "what is no date is no date")
chart = charts.area_chart_multi([{"t": "14:05", "v": 1}, {"t": "02.08. 22:11", "v": 2}, {"t": "2026-08", "v": 2}], "t", [{"key": "v", "label": "v", "slot": 1}])
check("14:05" in chart and "02.08. 22:11" in chart and "2026-08" in chart, "a label that is no whole day is left alone")

print("--- C) the pages ---")
accounts.create("admin", "longpassword", is_admin=True)
now = datetime.now(UTC)
with db.connect() as conn:
    conn.execute("INSERT INTO libraries (id, name, collection_type) VALUES ('films', 'Films', 'movies')")
    conn.execute("INSERT INTO items (id, type, name, library_id, runtime_ticks) VALUES ('film1', 'Movie', 'A film', 'films', 54000000000)")
    for number in range(20):
        started = (now - timedelta(days=number, hours=1)).strftime(db.TIME_FORMAT)
        conn.execute("INSERT INTO playback (session_key, user_id, user_name, item_id, item_name, item_type, library_id, client, device_name, play_method, bitrate,"
                     " started_at, last_seen_at, ended_at, watched_seconds, is_active) VALUES (?, 'u1', 'Jana', 'film1', 'A film', 'Movie', 'films', 'Web', 'TV',"
                     " 'DirectPlay', 8000000, ?, ?, ?, 5400, 0)", (f"p{number}", started, started, started))
client = TestClient(web.app)
client.post("/login", data={"username": "admin", "password": "longpassword"})


def page(path: str) -> str:
    answer = client.get(path)
    assert answer.status_code == 200, (path, answer.status_code)
    return " ".join(answer.text.split())


NAMES = "Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec"
CZECH, ENGLISH = r"\b\d{1,2}\.\d{1,2}\.20\d\d\b", rf"\b\d{{1,2}} (?:{NAMES}) 20\d\d\b"


def iso(html: str) -> list[str]:
    """The dates as the database has them in what a person reads (not in the addresses and the scripts)."""
    return re.findall(r"\b20\d\d-\d\d-\d\d\b", re.sub(r"<[^>]+>", " ", re.sub(r"<(script|style)\b.*?</\1>", " ", html)))


AXIS = r'class="axis-label">([^<]*)</text>'
since, until = (now - timedelta(days=9)).strftime("%Y-%m-%d"), now.strftime("%Y-%m-%d")
for path, name in ((f"/video/overview?since={since}&until={until}", "the overview"), ("/history", "the history"), (f"/history?day={until}&kind=both", "a day's history"), (f"/network?since={since}&until={until}", "the network"),
                   ("/settings?section=tasks", "the tasks"), ("/library", "the library")):
    html = page(path)
    left = [m.group(0) for m in re.finditer(CZECH, html)] + iso(html)
    check(not left and (name in ("the tasks", "the library") or re.search(ENGLISH, html)), f"English, {name}: every date with the month's name", left[:4])
axis = [label for label in re.findall(AXIS, page(f"/video/overview?since={since}&until={until}")) if re.search(r"\d", label) and not label.endswith("h")]
check(any(re.fullmatch(rf"\d{{1,2}} (?:{NAMES})", label) for label in axis) and not [a for a in axis if re.fullmatch(r"\d\d-\d\d", a)], "and the axis of its chart too", axis[:8])

number = page(f"/network?since={since}&until={until}")
check(re.search(rf"\d (?:{NAMES}) \d\d:\d\d", re.sub(r"<svg.*?</svg>", "", number)), "the time of the network's peak as well")
check(re.fullmatch(r"\d\d\.\d\d\. \d\d:\d\d", stats.bandwidth_summary(30)["peak_at"]), "but not in the API, which promised numbers",
      stats.bandwidth_summary(30)["peak_at"])

long = f"/network?since={(now - timedelta(days=18)).strftime('%Y-%m-%d')}&until={until}"
page(long)                                               # an English reader first
partial = f"/partials/network-live?since={(now - timedelta(days=18)).strftime('%Y-%m-%d')}&until={until}"
english = page(partial)
db.set_setting("ui_language", "cs")
czech = page(partial)
check(re.search(rf"\d (?:{NAMES}) \d\d:\d\d", english) and not re.search(rf"\d (?:{NAMES}) \d\d:\d\d", czech) and re.search(r"\d{1,2}\.\d{1,2}\. \d\d:\d\d", czech),
      "the remembered curve of the network speaks to each reader in their language", re.findall(AXIS, czech)[-3:])
html = page(f"/video/overview?since={since}&until={until}")
check(re.search(CZECH, html) and not iso(html) and not re.search(ENGLISH, html), "Czech: numbers, one notation on the whole page",
      [re.findall(CZECH, html)[:3], iso(html)[:3], re.findall(ENGLISH, html)[:3]])
switch(False)
html = page(f"/video/overview?since={since}&until={until}")
check(re.search(CZECH, html) and iso(html), "switched off again: as it always was")
db.set_setting("ui_language", "en")

print("--- D) what the fields understand ---")
READ = {"1.8.2026": "2026-08-01", "01. 08. 2026": "2026-08-01", "1/8/2026": "2026-08-01", "2026-08-01": "2026-08-01", "2026-08-01 21:30": "2026-08-01 21:30",
        "1 Aug 2026": "2026-08-01", "1 aug 2026": "2026-08-01", "1. August 2026": "2026-08-01", "1 ago 2026": "2026-08-01", "3 sept 2026": "2026-09-03",
        "3 Sep. 2026": "2026-09-03", "28 dic 2026": "2026-12-28", "1 enero 2026": "2026-01-01",
        "31 Feb 2026": None, "1 xyz 2026": None, "Aug 2026": None, "": None, "1 Aug": None}
for on in (False, True):
    switch(on)
    wrong = {text: periods._date_from_text(text) for text, day in READ.items() if periods._date_from_text(text) != day}
    check(not wrong, f"every notation, with the switch {'on' if on else 'off'}", wrong)
for language in ("en", "es", "cs", "de"):
    back = [d for d in range(1, 13) if periods._date_from_text(in_language(language, formatting.date_human, f"2026-{d:02d}-09")) != f"2026-{d:02d}-09"]
    check(not back, f"{language}: what the page writes into a field comes back as the same day", back)
html = page(f"/video/overview?since={since}&until={until}")
value = re.search(r'id="[^"]*since"[^>]*value="([^"]*)" placeholder="([^"]*)"', html)
check(value and periods._date_from_text(value.group(1)) == since and value.group(2) == "1 Aug 2026", "the field shows the period and an example the page's way", value and value.groups())
answer = page(f"/history?period=custom&since={formatting.date_human(now - timedelta(days=2))}&until={until}")
check(answer.count('href="/user') >= 1 or "Jana" in answer, "and the history filters by a date with a name")

print("--- E) the calendar ---")
try:
    import _browser  # noqa: E402 - dev only (not in prod)
except ImportError:
    _browser = None


async def calendar() -> None:
    import websockets

    address, server = _browser.start_app(web.app)
    cookies = _browser.sign_in(address, "admin", "longpassword")
    chrome, devtools = await _browser.open_chrome(1280, 900)
    try:
        async with websockets.connect(devtools, max_size=None) as ws:
            browser = _browser.Browser(ws, address)
            await browser.enable()
            for name, content in cookies:
                await browser.command("Network.setCookie", name=name, value=content, url=address)
            for language, on, typed, shown, picked in (("en", True, "5 Aug 2026", "August 2026", "9 Aug 2026"), ("es", True, "5 ago 2026", "agosto de 2026", "9 ago 2026"),
                                                      ("cs", True, "5.8.2026", "srpen 2026", "9.8.2026"), ("en", False, "5.8.2026", "August 2026", "9.8.2026"),
                                                      ("en", True, "5.8.2026", "August 2026", "9 Aug 2026")):
                db.set_setting("ui_language", language)
                switch(on)
                db.forget_settings()
                await browser.go("/history?period=custom")
                await browser.js(f"(function () {{ var f = document.getElementById('f-since'); f.closest('[hidden]') && (f.closest('[hidden]').hidden = false); f.value = {json.dumps(typed)}; f.click(); }})()")
                title = await browser.js("(document.querySelector('.calendar') || {textContent: ''}).textContent")
                await browser.js("[].filter.call(document.querySelectorAll('.calendar-day'), function (b) { return b.textContent === '9'; })[0].click()")
                found = await browser.js("document.getElementById('f-since').value")
                check(shown in title and found == picked, f"{language}, {'on' if on else 'off'}: it reads {typed} and writes {picked}", [title[:40], found])
    finally:
        chrome.terminate()
        server.should_exit = True


if _browser is None or not _browser.is_available():
    print("Chrome or websockets are not here - skipped.")
else:
    asyncio.run(calendar())

print("--- F) the switch, and one place that writes dates ---")
db.set_setting("ui_language", "en")
form = {"ui_map_zoom": "click", "ui_skin": "new", "ui_exact_time": "0"}
client.post("/settings/interface", data=form | {SWITCH: "1"})
check(db.get_setting(SWITCH) == "1" and re.search(rf'name="{SWITCH}" value="1" checked', page("/settings?section=interface")), "saved on, and the page shows it")
client.post("/settings/interface", data=form | {SWITCH: "0"})
check(db.get_setting(SWITCH) == "0" and re.search(rf'name="{SWITCH}" value="0" checked', page("/settings?section=interface")), "saved off, and the page shows it")
client.post("/settings/interface", data=form | {SWITCH: "nonsense"})
check(db.get_setting(SWITCH) == "0", "anything else is off")
# (arr/bazarr/times.py reads the dates Bazarr writes.)
by_hand = [f"{file.relative_to(PROJECT)}:{number}" for file in sorted((PROJECT / "jellyscope").rglob("*.py")) if file.name not in ("formatting.py", "times.py")
           for number, line in enumerate(file.read_text(encoding="utf-8").splitlines(), 1) if re.search(r"%d\.%m|\{d\w*\.day\}\.", line)]
check(not by_hand, "only formatting.py knows how a person's date looks", by_hand)

print()
print("DONE - failures:", failures)
sys.exit(1 if failures else 0)
