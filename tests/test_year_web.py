"""The Year in review's pages: who may open whose year, when, the button on a viewer's page, the server's year for
the administrator, and what the page shows (web/users.py, templates/year.html).

Run: .venv/bin/python tests/test_year_web.py
"""
from __future__ import annotations

import html
import json
from contextlib import contextmanager
import os
import re
import sys
import tempfile
from datetime import UTC, date, datetime
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))

_tmp = tempfile.mkdtemp()
os.environ["JELLYFIN_URL"] = "http://127.0.0.1:1"
os.environ["JELLYFIN_API_KEY"] = "test-key"
os.environ["JELLYSCOPE_HOME"] = _tmp
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "year-pages.db")
os.environ["SECRET_KEY"] = "test-secret-key"
os.environ["JELLYSCOPE_DEMO"] = "0"

import httpx  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from jellyscope import access, accounts, db, dialect, jellyfin, seasonal, stats, web  # noqa: E402
from jellyscope.web import base as web_base  # noqa: E402

# Viewers sign in through Jellyfin (a fake one, as in test_viewer_scope): an account of a Jellyfin viewer has no
# local password.
JELLYFIN_ACCOUNTS = {("adam", "secret-a"): {"Id": "u-a", "Name": "Adam"}, ("cyril", "secret-c"): {"Id": "u-c", "Name": "Cyril"},
                     ("sef", "secret-s"): {"Id": "u-s", "Name": "Sef", "Policy": {"IsAdministrator": True}}}


def jellyfin_server(request: httpx.Request) -> httpx.Response:
    body = json.loads(request.content or b"{}")
    details = JELLYFIN_ACCOUNTS.get((body.get("Username", ""), body.get("Pw", "")))
    return httpx.Response(200, json={"User": details}) if details else httpx.Response(401, json={})


async def fake_client(self):
    self._client = httpx.AsyncClient(transport=httpx.MockTransport(jellyfin_server), base_url="http://jellyfin.test")
    return self


jellyfin.JellyfinClient.__aenter__ = fake_client

failures = 0


def check(condition: bool, label: str, detail: str = "") -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label} {detail}")
    if not condition:
        failures += 1


db.init_db()
ITEMS = {"dune": ("Dune", "Movie", None, None, "Sci-Fi"), "heat": ("<b>Heat</b>", "Movie", None, None, "Crime"),
         **{f"sev{n}": (f"Episode {n}", "Episode", "sev", "Severance", "Drama") for n in range(1, 4)}}
PLAYS = [("u-a", "dune", "2026-03-01 19:00:00", 2), *[("u-a", f"sev{n}", f"2026-03-02 {18 + n}:00:00", 0.5) for n in (1, 2, 3)],
         ("u-a", "heat", "2026-04-01 19:00:00", 0.5), ("u-b", "dune", "2026-02-01 19:00:00", 2),
         ("u-c", "dune", "2026-05-01 19:00:00", 0.5)]
with db.connect() as conn:
    for user_id, name in (("u-a", "Adam"), ("u-b", "Beata"), ("u-c", "Cyril"), ("u-s", "Sef")):
        conn.execute("INSERT INTO users (id, name, is_administrator, is_disabled, synced_at) VALUES (?, ?, 0, 0, ?)",
                     (user_id, name, db.utcnow()))
    for item_id, (name, kind, series, series_name, genres) in ITEMS.items():
        conn.execute("INSERT INTO items (id, name, type, series_id, series_name, genres) VALUES (?, ?, ?, ?, ?, ?)",
                     (item_id, name, kind, series, series_name, genres))
    for number, (user_id, item_id, when, hours) in enumerate(PLAYS):
        name, kind, _series, series_name, _genres = ITEMS[item_id]
        conn.execute(
            "INSERT INTO playback (session_key, user_id, user_name, item_id, item_name, item_type, series_name, client,"
            " device_name, play_method, started_at, last_seen_at, watched_seconds, paused_seconds, is_paused, is_active)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, 'Jellyfin Web', 'Living room TV', 'DirectPlay', ?, ?, ?, 0, 0, 0)",
            (f"w-{number}", user_id, {"u-a": "Adam", "u-b": "Beata", "u-c": "Cyril"}[user_id], item_id, name, kind,
             series_name, when, when, int(hours * 3600)))
    conn.commit()
accounts.create("admin", "longpassword", is_admin=True)
accounts.create("reader", "longpassword")
db.set_setting(access.LOGIN_KEY, "1")
db.forget_settings()
PASSWORDS = {"adam": "secret-a", "cyril": "secret-c", "sef": "secret-s"}


def login(username: str) -> TestClient:
    client = TestClient(web.app)
    client.post("/login", data={"username": username, "password": PASSWORDS.get(username, "longpassword")})
    return client


def on(day: date) -> None:
    seasonal.DATE_SOURCE = lambda: day


adam, cyril, admin, reader, sef = login("adam"), login("cyril"), login("admin"), login("reader"), login("sef")

print("--- in the window ---")
on(date(2026, 12, 20))
page = adam.get("/users/u-a").text
check('href="/users/u-a/year/2026"' in page, "the viewer's page offers the Year in review")
story = adam.get("/users/u-a/year/2026")
check(story.status_code == 200, "the viewer opens their year", str(story.status_code))
slides = re.findall(r'<section class="year-slide[^"]*" data-slide="([a-z_]+)"', story.text)
check({"intro", "hours", "plays", "top_movies", "top_series", "genres", "binge", "when", "first_last", "device", "others",
       "summary"} <= set(slides),
      "the slides with data are there", repr(slides))
check(slides[-2:] == ["next_year", "summary"], "a toast to the next year comes right before the summary", repr(slides[-3:]))


def next_year(page: str) -> str:
    found = re.search(r'<section class="year-slide[^"]*" data-slide="next_year".*?</section>', page, re.S)
    return html.unescape(re.sub(r"\s+", " ", found.group(0))) if found else ""     # "Here&#39;s" is "Here's"


toast = next_year(story.text)
check("Here's to 2027!" in toast and "In 2027, defend it." in toast,
      "first this year: defend the place in 2027 - the year counted from the year, not written", toast[-300:])
check("music" not in slides and "books" not in slides and "last_year" not in slides,
      "slides without data are left out (no music, no books, no last year)", repr(slides))
check(not re.search(r'<section class="year-slide[^"]*" data-slide="[a-z_]+">\s*</section>', story.text),
      "no empty slide")
themes = re.findall(r'<section class="year-slide[^"]*\byear-theme-([a-z]+)\b[^"]*" data-slide="[a-z_]+"', story.text)
check(len(themes) == len(slides) and all(a != b for a, b in zip(themes, themes[1:])),
      "every slide has its colour, and no two slides in a row share one (each tap is a cut)", repr(themes))
entrances = re.findall(r'<section class="year-slide[^"]*\byear-in-([a-z-]+)\b[^"]*" data-slide="[a-z_]+"', story.text)
check(len(entrances) == len(slides) and all(a != b for a, b in zip(entrances, entrances[1:]))
      and len(set(entrances)) >= len(slides) - 1, "every step comes in its own way, never two alike in a row", repr(entrances))
check("Just a few moments - " in story.text and "Just one more episode" in story.text,
      "the lines answer the numbers: four hours are a few moments, three episodes are just one more")
check("&lt;b&gt;Heat&lt;/b&gt;" in story.text and "<b>Heat</b>" not in story.text, "a title is written as text")
check(not any(word in story.text for word in ("Beata", "Cyril", "u-b", "u-c")), "nothing of the other viewers")
check("Severance" in story.text and "Dune" in story.text, "the titles are there")
check("Film of the year: Dune." in story.text and "Show of the year: Severance." in story.text,
      "a winner among the films and one among the shows")
dial = re.search(r'class="year-dial" style="--hour12: (\d+)', story.text)
check(dial is not None and dial.group(1) == "7", "the clock has 12 hours: Adam's evening at 19:00 points at the seven",
      dial.group(0) if dial else "no dial")
check(adam.get("/users/u-b/year/2026").status_code == 403, "a viewer cannot open another viewer's year")
check(adam.get("/users/u-a/year/2025").status_code == 404, "only the current year")
check(cyril.get("/users/u-c/year/2026").status_code == 404 and "/year/2026" not in cyril.get("/users/u-c").text,
      "half an hour is no year to review: no button, no page")

print("--- the server's year ---")
server = admin.get("/year/2026")
check(server.status_code == 200 and 'data-slide="others"' not in server.text, "the administrator opens the server's year",
      str(server.status_code))
# Who played the first and the last title, who uses the favourite device most and whose the longest binge is - for
# the administrator only, on those three slides and nowhere else (the summary is the picture that gets shared) - the
# owner, 21. 12. 2026.
slides = {m.group(1): m.group(0) for m in re.finditer(r'<section[^>]*data-slide="([a-z_]+)".*?</section>', server.text, re.S)}
first_last, device, binge = slides.get("first_last", ""), slides.get("device", ""), slides.get("binge", "")
check("Played by Beata" in first_last and "Played by Cyril" in first_last,
      "the server's year says who played the first and the last title", first_last[:300])
check("Mostly used by Adam, Beata, Cyril" in device, "and who uses the favourite device most", device[:300])
check("Played by Adam" in binge, "and whose the longest binge is", binge[:300])
# The rest of the page without those four lines: no name in the title, in data for the script or on another slide
# (the review of 1.10.2: the check looked at the slides only).
WHO_LINES = re.compile(r'<p class="year-(?:ticket-who|line)">(?:Played by|Mostly used by) [^<]*</p>')
outside = WHO_LINES.sub("", server.text)
check(len(WHO_LINES.findall(server.text)) == 4 and not any(name in outside for name in ("Adam", "Beata", "Cyril")),
      "no viewer's name anywhere else on the page, the shared summary included", repr(WHO_LINES.findall(server.text)))
# More viewers at the device than WHO_AT_MOST: the rest as a count.
real_server_year = stats.server_year


def server_year_with_two_more(year: int) -> dict:
    """The server's year, with two more viewers at the favourite device than it names."""
    review = real_server_year(year)
    return {**review, "device": {**review["device"], "more": 2}}


stats.server_year = server_year_with_two_more
try:
    more_page = admin.get("/year/2026").text
finally:
    stats.server_year = real_server_year
check("Mostly used by Adam, Beata, Cyril +2" in more_page, "the rest of the device's viewers as a count",
      repr(WHO_LINES.findall(more_page)))
own = adam.get("/users/u-a/year/2026").text
check("Played by" not in own and "Mostly used by" not in own, "a viewer's own year names nobody")
server_toast = next_year(server.text)
check("Here's to 2027!" in server_toast and "more evenings together in 2027" in server_toast,
      "the server's year raises a glass to 2027 without any place", server_toast[-300:])
check("So close to first. In 2027, go and take it." in next_year(admin.get("/users/u-b/year/2026").text),
      "second this year: go for the first place - every place has a line of its own")
check('href="/year/2026"' in admin.get("/users").text, "the Users page leads the administrator to it")
check(reader.get("/year/2026").status_code == 403 and 'href="/year/2026"' not in reader.get("/users").text,
      "a reader neither opens nor sees it")
check('href="/year/2026"' in sef.get("/users/u-s").text,
      "an administrator signed in through Jellyfin finds it on their own page (My statistics)")

print("--- the window with the Year in review: once a year, on the first whole page ---")
GREETING = re.compile(r'<dialog class="year-greeting"[^>]*>.*?</dialog>', re.S)


def forget(username: str) -> None:
    """As if the account had not seen the window this year."""
    with db.connect() as conn:
        conn.execute("UPDATE accounts SET year_greeted = NULL WHERE LOWER(username) = ?", (username,))
        conn.commit()


def greeted(username: str) -> str | None:
    row = db.query_one("SELECT year_greeted FROM accounts WHERE LOWER(username) = ?", (username,))
    return row["year_greeted"] if row else "no account"


def window(client: TestClient, path: str, **headers: str) -> str:
    found = GREETING.search(client.get(path, headers=headers).text)
    return found.group(0) if found else ""


on(date(2026, 12, 10))
forget("adam")
check(window(adam, "/users/u-a") == "" and greeted("adam") is None, "before the 15th no window and nothing kept")
on(date(2026, 12, 16))
first = window(adam, "/users/u-a")
check('data-open-on-load' in first and 'href="/users/u-a/year/2026"' in first and greeted("adam") == "2026",
      "the first whole page in the window offers the own year - in a session signed in before", first[:300])
check(adam.get("/users/u-a/year/2026").status_code == 200, "and the link opens it (a viewer has the others' names hidden)")
forget("adam")                      # (the window was used up above: show it once more to see where it sits)
page_with_window = adam.get("/users/u-a").text
check(page_with_window.find('<dialog class="year-greeting"') < page_with_window.find("</main>")
      and page_with_window.find('<main class="main">') < page_with_window.find('<dialog class="year-greeting"'),
      "the window sits inside <main> - a screen reader finds it in a landmark (accesslint: region)")
check(window(adam, "/users/u-a") == "", "the next page asks no more")
forget("adam")
check(window(adam, "/users/u-a", **{"X-Requested-With": "fetch"}) == "" and greeted("adam") is None,
      "a page's own request does not use the window up")
check(window(adam, "/users/u-a") != "", "the next whole page shows it")
forget("adam")
adam.get("/users/u-a/year/2026")
check(greeted("adam") == "2026" and window(adam, "/users/u-a") == "", "whoever opened the year by themselves is not asked")
forget("cyril")
check(window(cyril, "/users/u-c") == "" and greeted("cyril") is None, "half an hour is no year: no window")
forget("reader")
users_page = reader.get("/users")
check(users_page.status_code == 200 and not GREETING.search(users_page.text), "a local account without a viewer: no window")
forget("admin")
check('href="/year/2026"' in window(admin, "/users") and greeted("admin") == "2026",
      "the administrator without a viewer of their own is offered the server's year")
forget("sef")
check('href="/year/2026"' in window(sef, "/users/u-s"),
      "so is an administrator from Jellyfin who watched nothing this year")
on(date(2026, 12, 20))

print("--- a reader with names hidden ---")
db.set_setting("reader_anonymise", "1")
db.forget_settings()
users_page = reader.get("/users").text
hidden = re.search(r'href="/users/(hidden-\d+)"', users_page)
check(hidden is not None, "the reader's list links a hidden id")
if hidden:
    year_page = reader.get(f"/users/{hidden.group(1)}").text
    link = f'href="/users/{hidden.group(1)}/year/2026"'
    reader_story = reader.get(f"/users/{hidden.group(1)}/year/2026")
    check(reader_story.status_code == 200 and not any(w in reader_story.text for w in ("Adam", "Beata", "u-a", "u-b", "Living room TV")),
          "a hidden viewer's year: no real name, id or device name", str(reader_story.status_code))
    check(link in year_page, "the button on a hidden viewer's page keeps the hidden id")
db.set_setting("reader_anonymise", "0")
db.forget_settings()

print("--- the administrator switches the Year in review off and on (Settings -> Interface) ---")
on(date(2026, 12, 20))
check('name="ui_year_review" value="1" checked' in admin.get("/settings?section=interface").text,
      "Settings -> Interface has the Year in review, on by default")
admin.post("/settings/interface", data={"ui_events": "1"})
check(adam.get("/users/u-a/year/2026").status_code == 200, "a form without the field (an older page) turns nothing off")
admin.post("/settings/interface", data={"ui_events": "1", "ui_year_review": "0"})
forget("adam")
check(adam.get("/users/u-a/year/2026").status_code == 404 and "/year/2026" not in adam.get("/users/u-a").text
      and admin.get("/year/2026").status_code == 404 and 'href="/year/2026"' not in admin.get("/users").text
      and greeted("adam") is None, "switched off: no year, no button, no window")
check('name="ui_year_review" value="0" checked' in admin.get("/settings?section=interface").text, "and the form says off")
admin.post("/settings/interface", data={"ui_events": "1", "ui_year_review": "1"})
check(adam.get("/users/u-a/year/2026").status_code == 200, "switched on again: the year is back")

print("--- outside the window ---")
db.set_setting("ui_language", "cs")
db.forget_settings()
on(date(2027, 1, 2))
closed = html.unescape(admin.get("/year/2026").text)
check("Rok v kostce tu teď není." in closed, "the address of a closed year says so in the reader's language", closed[closed.find("404"):][:200])
db.set_setting("ui_language", "en")
db.forget_settings()
for day in (date(2026, 12, 10), date(2027, 1, 2)):
    on(day)
    check(adam.get("/users/u-a/year/2026").status_code == 404 and "/year/" not in adam.get("/users/u-a").text,
          f"{day}: no Year in review, no button")
check(admin.get("/year/2026").status_code == 404, "the server's year closes too")
on(date(2030, 12, 20))
check(adam.get("/users/u-a").status_code == 200 and adam.get("/users/u-a/year/2030").status_code == 404,
      "a test date years ahead: no Year in review, no error")

print("--- from which day to which, as the administrator set it ---")


def window_days(opens: str, closes: str) -> None:
    db.set_settings({web_base.YEAR_REVIEW_FROM: opens, web_base.YEAR_REVIEW_TO: closes})
    db.forget_settings()


def has_year_on(day: date) -> bool:
    """Does Adam have his year 2026 on that day - the page and the button alike?"""
    on(day)
    page, button = adam.get("/users/u-a/year/2026").status_code == 200, "/year/2026" in adam.get("/users/u-a").text
    check(page == button, f"{day}: the page and its button agree", [page, button])
    return page


check(web_base.year_review_days() == ((12, 15), (12, 31)), "15 to 31 December until somebody says otherwise", web_base.year_review_days())
window_days("12-20", "01-06")
check([has_year_on(day) for day in (date(2026, 12, 19), date(2026, 12, 20), date(2026, 12, 31), date(2027, 1, 1), date(2027, 1, 6), date(2027, 1, 7))]
      == [False, True, True, True, True, False], "20 December to 6 January: both days in, the year stays 2026 over New Year")
on(date(2026, 12, 31))
forget("adam")
check(window(adam, "/users/u-a") != "" and greeted("adam") == "2026", "the invitation comes in December")
on(date(2027, 1, 2))
check(window(adam, "/users/u-a") == "", "and not again in January")
forget("adam")
check('href="/users/u-a/year/2026"' in window(adam, "/users/u-a"), "whoever did not come in December is invited to the same year in January")
check(adam.get("/users/u-a/year/2027").status_code == 404 and admin.get("/year/2026").status_code == 200, "no year 2027 in January, and the server's year is open as well")
for opens, closes in (("", ""), ("13-45", "nonsense"), ("06-01", "08-31"), ("12-32", "01-00")):
    window_days(opens, closes)
    check(web_base.year_review_days() == ((12, 15), (12, 31)), f"{opens!r} to {closes!r} are no days of the season: the usual ones hold", web_base.year_review_days())
window_days("12-15", "12-31")
INTERFACE = "/settings?section=interface"


def chosen(page: str) -> dict[str, str]:
    """What the four lists on the page say: {name: the chosen value}."""
    return {name: re.search(r'value="(\d\d)" selected', options).group(1)                       # type: ignore[union-attr]
            for name, options in re.findall(r'<select[^>]*name="(year_(?:from|to)_\w+)"[^>]*>(.*?)</select>', page, re.S)}


def set_days(first: tuple[str, str], last: tuple[str, str], **others: str) -> str:
    """The Interface page saved with these days (day, month); returns the page that comes back."""
    answer = admin.post("/settings/interface", data={"ui_year_review": "1", "year_from_day": first[0], "year_from_month": first[1],
                                                     "year_to_day": last[0], "year_to_month": last[1], **others})
    db.forget_settings()
    return answer.text


page = admin.get(INTERFACE).text
check(chosen(page) == {"year_from_day": "15", "year_from_month": "12", "year_to_day": "31", "year_to_month": "12"}, "the page shows 15 to 31 December", str(chosen(page)))
months = re.findall(r'<option value="(\d+)"', re.search(r'<select[^>]*name="year_to_month"[^>]*>(.*?)</select>', page, re.S).group(1))    # type: ignore[union-attr]
check(months == ["12", "01"], "December and January are all there is to choose", str(months))
page = set_days(("20", "12"), ("06", "01"))
check(web_base.year_review_days() == ((12, 20), (1, 6)) and chosen(page) == {"year_from_day": "20", "year_from_month": "12", "year_to_day": "06", "year_to_month": "01"}
      and "Saved." in page, "20 December to 6 January: saved and shown", str([web_base.year_review_days(), chosen(page)]))
page = set_days(("20", "12"), ("10", "12"), ui_events="0")
check(web_base.year_review_days() == ((12, 20), (1, 6)) and "the last one is before the first" in html.unescape(page) and db.get_setting("ui_events") == "0",
      "the last day before the first: the days stay, the page says so, and what else it had is saved", str(web_base.year_review_days()))
check(web_base.year_review_days() == ((12, 20), (1, 6)) and set_days(("05", "01"), ("20", "12")) and web_base.year_review_days() == ((12, 20), (1, 6)),
      "January before December is such an order too")
older = admin.post("/settings/interface", data={"ui_year_review": "1"}).text
db.forget_settings()
check(web_base.year_review_days() == ((12, 20), (1, 6)) and "Saved." in older, "a form without the fields (an older page) leaves the days alone and is saved as any other")
both = html.unescape(set_days(("20", "12"), ("10", "12"), ui_dashboard="1", dashboard_name=""))
check("needs a page name" in both and "the last one is before the first" in both, "a second thing wrong on the page does not hide the first", both[both.find("flash"):][:300])
db.set_settings({"task_purge_enabled": "1", "history_retention_days": "365"})
db.forget_settings()
HINT = "the beginning of the year will be missing"
on(date(2027, 1, 2))
page = html.unescape(admin.get(INTERFACE).text)
check(HINT in page and "keeps only 365 days" in page and "At least 371 days" in page, "the history cleared after 365 days and the year open to 6 January: the page says how long to keep it", page[page.find("year_to_month"):][:900])
db.set_settings({"history_retention_days": "371"})
db.forget_settings()
check(HINT not in html.unescape(admin.get(INTERFACE).text), "kept long enough: no such word")
db.set_settings({"task_purge_enabled": "0", "history_retention_days": "365"})
db.forget_settings()
check(HINT not in html.unescape(admin.get(INTERFACE).text), "nor with the clearing off")
window_days("12-15", "12-31")
db.set_settings({"task_purge_enabled": "1"})
db.forget_settings()
check(HINT not in html.unescape(admin.get(INTERFACE).text), "nor in the usual days")
db.set_settings({"task_purge_enabled": "0"})
window_days("12-20", "01-06")
for first, last in ((("01", "06"), ("31", "08")), (("00", "12"), ("31", "12")), (("32", "12"), ("31", "01")), (("x", "12"), ("", "")), (("15", "12"), ("31", "02")), (("5", "12"), ("6", "1"))):
    set_days(first, last)
    check(web_base.year_review_days() == ((12, 20), (1, 6)), f"{first} to {last}, what the lists do not have: the days stay", str(web_base.year_review_days()))
set_days(("24", "12"), ("24", "12"))
check(web_base.year_review_days() == ((12, 24), (12, 24)), "one day is a window too", str(web_base.year_review_days()))
on(date(2026, 12, 20))
check(adam.get("/users/u-a/year/2026").status_code == 404 and "/year/2026" not in adam.get("/users/u-a").text, "a window moved away from today closes the year at once")
window_days("12-15", "12-31")

print("--- the window goes by the app's time zone, not the process's ---")


class ProcessDay(date):
    @classmethod
    def today(cls):                     # the process runs in UTC: there it is still 31 December
        return date(2026, 12, 31)


class ProcessClock(datetime):
    @classmethod
    def now(cls, tz=None):
        moment = datetime(2026, 12, 31, 23, 30, tzinfo=UTC)
        return moment.astimezone(tz) if tz else moment.replace(tzinfo=None)


seasonal.DATE_SOURCE = None
real_day, real_clock = seasonal.date, getattr(seasonal, "datetime", None)
seasonal.date, seasonal.datetime = ProcessDay, ProcessClock
zone_before = db.get_setting("app_timezone", "")
db.set_setting("app_timezone", "Asia/Tokyo")
db.forget_settings()
check(adam.get("/users/u-a/year/2026").status_code == 404, "in Tokyo it is 1 January already: closed")
db.set_setting("app_timezone", "UTC")
db.forget_settings()
check(adam.get("/users/u-a/year/2026").status_code == 200, "in UTC it is still 31 December: open")
seasonal.date = real_day
if real_clock is None:
    del seasonal.datetime
else:
    seasonal.datetime = real_clock
db.set_setting("app_timezone", zone_before)
db.forget_settings()

print("--- the language ---")
on(date(2026, 12, 20))
check("front of the screen" in adam.get("/users/u-a/year/2026").text, "English by default")
db.set_setting("ui_language", "cs")
db.forget_settings()
czech = adam.get("/users/u-a/year/2026").text
check("u obrazovky" in czech and "obrazovka si odpočinula" in czech and 'data-label-share="Sdílet obrázek"' in czech,
      "Czech when the server speaks Czech; the share button says sharing, not a portion")
db.set_setting("ui_language", "en")
db.forget_settings()
check('data-label-share="Share image"' in adam.get("/users/u-a/year/2026").text, "the English share button")
check("In 2026 these started on the server with you first" in admin.get("/users/u-b/year/2026").text,
      "Beata saw Dune first that year")

print("--- the words hold in December and in January ---")
# In January the story tells the year that has just ended: "this year" would be the new one and "last year" the told one.
LEANS_ON_TODAY = re.compile(r"\b(next year|this year|last year|so far|yet|příští\w*|letos\w*|letoš\w*|loni|loňsk\w*|vloni|zatím|dosud"
                            r"|que viene|este año|año pasado|hasta ahora|todavía)\b", re.I)
check(all(LEANS_ON_TODAY.search(text) for text in ("Plays this year", "O 5 % víc než loni", "Přehrání za letošek", "¿El año que viene?"))
      and not LEANS_ON_TODAY.search("Díky za rok. Popcorn na další je připravený."), "the search finds such words")
said = set()
for name in ("year.html", "_year_greeting.html"):
    template = (PROJECT / "jellyscope/templates" / name).read_text(encoding="utf-8")
    said |= {a or b for a, b in re.findall(r"""_n?\(\s*(?:"((?:[^"\\]|\\.)*)"|'((?:[^'\\]|\\.)*)')""", template)}
check(len(said) > 100, "the sentences of the story are read", str(len(said)))
for language in ("en", "cs", "es"):
    texts = json.loads((PROJECT / f"jellyscope/translations/{language}.json").read_text(encoding="utf-8"))
    leaning = sorted(text for key, text in texts.items() if (key in said or key.rsplit("_", 1)[0] in said) and LEANS_ON_TODAY.search(text))
    check(not leaning, f"no sentence of the story in {language} leans on today", str(leaning[:5]))
with db.connect() as conn:
    conn.execute("INSERT INTO playback (session_key, user_id, user_name, item_id, item_name, item_type, client, device_name, play_method, started_at, last_seen_at,"
                 " watched_seconds, paused_seconds, is_paused, is_active) VALUES ('old-year', 'u-a', 'Adam', 'heat', 'Heat', 'Movie', 'Jellyfin Web', 'Desk', 'DirectPlay',"
                 " '2025-05-01 18:00:00', '2025-05-01 20:00:00', 7200, 0, 0, 0)")
window_days("12-15", "01-06")
on(date(2027, 1, 2))
real_viewer_year, real_server = stats.viewer_year, stats.server_year


def slides_of(path: str, **changes: object) -> dict[str, str]:
    """The story drawn over made-up numbers: {slide: what it says}."""
    stats.viewer_year = lambda viewer, year: {**real_viewer_year(viewer, year), **changes}
    stats.server_year = lambda year: {**real_server(year), **changes}
    try:
        page = admin.get(path).text
    finally:
        stats.viewer_year, stats.server_year = real_viewer_year, real_server
    return {name: " ".join(html.unescape(re.sub(r"<[^>]+>", " ", body)).split())
            for name, body in re.findall(r'<section class="year-slide[^"]*" data-slide="(\w+)"[^>]*>(.*?)</section>', page, re.S)}


OWN, SERVER, drawn_of = "/users/u-a/year/2026", "/year/2026", []
for path, changes, slide, says in (
        (OWN, {"hours": 20, "last_year_hours": 10}, "last_year", ("Compared with 2025", "100 % more than in 2025", "In 2025: 10", "The volume went up.")),
        (OWN, {"hours": 5, "last_year_hours": 10}, "last_year", ("50 % less than in 2025", "than the one before")),
        (SERVER, {"hours": 10, "last_year_hours": 10}, "last_year", ("As much as in 2025",)),
        (OWN, {"hours": 5}, "hours", ("In front of the screen in 2026", "Just a few moments - ")), (SERVER, {"hours": 5}, "hours", ("Played on the server in 2026",)),
        (OWN, {"rank": 1, "above_percent": None}, "next_year", ("Here's to 2027!", "First place. In 2027, defend it.")),
        (OWN, {"rank": 2, "above_percent": None}, "next_year", ("In 2027, go and take it.",)), (OWN, {"rank": 3, "above_percent": None}, "next_year", ("Bronze. In 2027, aim for gold.",)),
        (OWN, {"rank": 4, "above_percent": None}, "next_year", ("Fourth place - in 2027 the podium",)), (OWN, {"rank": 5, "above_percent": None}, "next_year", ("Fifth place - in 2027, climb higher.",)),
        (OWN, {"rank": 4, "above_percent": None}, "others", ("Just off the podium. Maybe in 2027?",)),
        (OWN, {"rank": None, "above_percent": 80}, "next_year", ("In 2027, the top five are waiting.",)), (OWN, {"rank": None, "above_percent": 50}, "next_year", ("In 2027, pull ahead.",)),
        (OWN, {"rank": None, "above_percent": 20}, "next_year", ("A fresh year, a fresh watchlist - 2027 is yours.",)), (SERVER, {}, "next_year", ("more evenings together in 2027",))):
    told = slides_of(path, **changes)
    drawn_of.append(told)
    check(all(one in told.get(slide, "") for one in says), f"{slide} with {changes or 'the server'}", told.get(slide, "no such slide"))
check(not [text for told in drawn_of for text in told.values() if "{" in text], "no placeholder is left on a slide", str([t for told in drawn_of for t in told.values() if "{" in t][:3]))
january = " ".join(html.unescape(adam.get("/users/u-a/year/2026").text).split())
check("Compared with 2025" in january and "than in 2025" in january and "In 2025: " in january and "Plays in 2026" in january and "Here's to 2027!" in january,
      "in January the story says the years by their numbers", january[january.find("Compared"):][:300])
window_days("12-15", "12-31")
on(date(2026, 12, 20))
with db.connect() as conn:
    conn.execute("DELETE FROM playback WHERE session_key = 'old-year'")

print("--- more viewers: outside the top five, music and books, a long year ---")
with db.connect() as conn:
    for user_id, name in (("u-d", "Dana"), *[(f"u-h{n}", f"Heavy {n}") for n in range(1, 6)]):
        conn.execute("INSERT INTO users (id, name, is_administrator, is_disabled, synced_at) VALUES (?, ?, 0, 0, ?)",
                     (user_id, name, db.utcnow()))
    conn.execute("INSERT INTO items (id, name, type) VALUES ('song', 'Song', 'Audio')")
    conn.execute("INSERT INTO music_track (id, name, artist) VALUES ('song', 'Song', 'Very Private Artist')")
    conn.execute("INSERT INTO items (id, name, type) VALUES ('tome', 'Private Diary', 'Book')")
    more = [("u-d", "dune", "Dune", "Movie", 30), ("u-d", "song", "Song", "Audio", 1), ("u-d", "tome", "Private Diary", "Book", 1),
            *[(f"u-h{n}", "heat", "<b>Heat</b>", "Movie", 10) for n in range(1, 6)]]
    for number, (user_id, item_id, name, kind, hours) in enumerate(more):
        conn.execute(
            "INSERT INTO playback (session_key, user_id, user_name, item_id, item_name, item_type, client, device_name,"
            " play_method, started_at, last_seen_at, watched_seconds, paused_seconds, is_paused, is_active)"
            " VALUES (?, ?, ?, ?, ?, ?, 'Jellyfin Web', 'Desk', 'DirectPlay', '2026-08-01 18:00:00',"
            " '2026-08-01 18:00:00', ?, 0, 0, 0)", (f"more-{number}", user_id, user_id, item_id, name, kind, int(hours * 3600)))
    conn.commit()
adam_now = adam.get("/users/u-a/year/2026").text
check("More than 20 % of the viewers watched less than you" in adam_now and "among the viewers" not in adam_now
      and "<dt>Rank</dt>" not in adam_now, "7th of nine: only the share, no place on the slide nor in the summary")
check('data-rank="More than 20 % of the viewers watched less than you"' in adam_now, "the image says the share too")
dana = admin.get("/users/u-d/year/2026").text
check("That is more than 1 day." in dana and "almost" not in dana, "30 hours are more than a day, not almost one")
check("A handful of proper evenings." in dana and "Just a few moments" not in dana, "thirty hours get a different line")
db.set_setting("reader_anonymise", "0")
db.forget_settings()
by_reader = reader.get("/users/u-d/year/2026").text
check('data-slide="music"' in by_reader and "Very Private Artist" in by_reader and 'data-slide="books"' in by_reader,
      "a reader with ...including who listened / who read sees Dana's music and books")
db.set_setting(access.area_key(access.READER, access.BY_KEY["music_who"]), "0")
db.set_setting(access.area_key(access.READER, access.BY_KEY["books_who"]), "0")
db.forget_settings()
by_reader = reader.get("/users/u-d/year/2026").text
check('data-slide="music"' not in by_reader and "Very Private Artist" not in by_reader
      and 'data-slide="books"' not in by_reader and "Private Diary" not in by_reader,
      "without those rights: no music and no books in the year either (as on the viewer's page)")

print("--- the window after the review: a prefetch, a locked database, Open closes it, asked again, an admin ---")


@contextmanager
def account_locked(username: str):
    """Another writer holds the account's row (in SQLite the whole database) while a page is drawn."""
    with db.connect() as conn:
        if db.current_dialect() == dialect.POSTGRES:
            conn.execute("SELECT id FROM accounts WHERE LOWER(username) = ? FOR UPDATE", (username,))
        else:
            conn.execute("BEGIN IMMEDIATE")
        try:
            yield
        finally:
            conn.rollback()


def watched(key: str, user_id: str, hours: float) -> None:
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO playback (session_key, user_id, user_name, item_id, item_name, item_type, client, device_name,"
            " play_method, started_at, last_seen_at, watched_seconds, paused_seconds, is_paused, is_active)"
            " VALUES (?, ?, ?, 'dune', 'Dune', 'Movie', 'Jellyfin Web', 'Desk', 'DirectPlay', '2026-09-01 18:00:00',"
            " '2026-09-01 18:00:00', ?, 0, 0, 0)", (key, user_id, user_id, int(hours * 3600)))
        conn.commit()


on(date(2026, 12, 20))
forget("adam")
check(window(adam, "/users/u-a", **{"Sec-Purpose": "prefetch"}) == "" and greeted("adam") is None,
      "a page the browser only fetches ahead (Sec-Purpose: prefetch) does not use the window up")
forget("adam")
with account_locked("adam"):
    locked = adam.get("/users/u-a")
check(locked.status_code == 200 and not GREETING.search(locked.text) and greeted("adam") is None,
      "another writer holding the database: the page comes without the window, nothing breaks", str(locked.status_code))
shown = window(adam, "/users/u-a")
check(shown != "" and greeted("adam") == "2026", "the next page shows it")
check(re.search(r'<a class="year-greeting-open"[^>]*data-close-modal', shown) is not None,
      "Open closes the window as it leaves - a page back from the browser's cache does not show it again")
forget("cyril")
check(window(cyril, "/users/u-c") == "", "half an hour: no window - and the session notes it asked")
watched("late-cyril", "u-c", 1)
check(window(cyril, "/users/u-c") == "", "an hour watched later: within the hour the session does not ask again")
ask_again, web_base.YEAR_ASK_AGAIN = web_base.YEAR_ASK_AGAIN, 0
check('href="/users/u-c/year/2026"' in window(cyril, "/users/u-c"),
      "after the hour the session asks again - and the year is there now (a session lasts weeks)")
web_base.YEAR_ASK_AGAIN = ask_again
watched("late-sef", "u-s", 2)
forget("sef")
check(sef.get("/users/u-s/year/2026").status_code == 200 and greeted("sef") == "2026",
      "an administrator from Jellyfin who opens their own year is not invited to it again")

print(f"\nDONE - failures: {failures}")
sys.exit(1 if failures else 0)
