# -*- coding: utf-8 -*-
r"""The grid of days and hours: one viewer's on their page, and a click on a cell opens its plays in History.

"When people watch" on the Overview counts everybody. A viewer's page has the same grid of that one viewer, and
every cell of both leads to History filtered to the plays the cell counts.

Watched here:

* every linked cell opens exactly the plays it counts - on both pages, over the last N days, over two dates and
  over the whole history, with the app in a zone where the local day is not the day in UTC;
* an empty cell leads nowhere, and none does over a period History cannot filter by (a part of a day);
* the filter survives paging, the bar of new plays and another choice in the filter's window, and shows as one chip;
* a nonsense cell in the address limits nothing;
* who may not see what others watched gets no grid of theirs, and who may not open History no links;
* a viewer gets no links on the Overview (History shows them only their own plays), on their own page they do;
* with hidden names the links carry the stand-in id.

Run:
    .venv/bin/python tests/test_heatmap_links.py
"""
from __future__ import annotations

import html
import os
import re
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))

_tmp = tempfile.mkdtemp()
os.environ["JELLYFIN_URL"] = "http://127.0.0.1:1"
os.environ["JELLYFIN_API_KEY"] = "test-key"
os.environ["JELLYSCOPE_HOME"] = _tmp
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "heatmap.db")
os.environ["SECRET_KEY"] = "test-key-long-enough-for-signing"
os.environ["JELLYSCOPE_DEMO"] = "0"

from fastapi.testclient import TestClient  # noqa: E402

from jellyscope import access, accounts, charts, config, db, dialect  # noqa: E402
from jellyscope.web import app  # noqa: E402

failures = 0


def check(condition: bool, label: str, detail: object = "") -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label} {detail if not condition else ''}")
    if not condition:
        failures += 1


# Ten hours ahead of UTC: a morning there is the evening of the day before in UTC.
ZONE = ZoneInfo("Australia/Brisbane")
db.init_db()
db.set_setting("app_timezone", "Australia/Brisbane")
db.set_setting("ui_language", "en")
config.use_time_zone("Australia/Brisbane")
UTC = ZoneInfo("UTC")
TODAY = datetime.now(ZONE).replace(hour=0, minute=0, second=0, microsecond=0)
ADAM, EVA = "a1aaaaaa", "b2bbbbbb"
NAMES = {ADAM: "Adam", EVA: "Eva"}
plays: list[tuple[str, datetime, int, str]] = []


def play(who: str, days_ago: int, hour: int, minute: int, seconds: int = 1800, kind: str = "Movie") -> None:
    plays.append((who, TODAY - timedelta(days=days_ago) + timedelta(hours=hour, minutes=minute), seconds, kind))


# Either side of midnight, of an hour and of the period's first day; the same cell in three weeks; music in a cell of a film.
for who, days_ago, hour, minute in ((ADAM, 1, 0, 0), (ADAM, 1, 23, 59), (ADAM, 2, 20, 0), (ADAM, 2, 20, 59), (ADAM, 2, 21, 0),
                                    (ADAM, 9, 20, 15), (ADAM, 16, 20, 15), (ADAM, 6, 0, 0), (ADAM, 7, 23, 59), (ADAM, 200, 5, 5),
                                    (EVA, 2, 20, 30), (EVA, 3, 9, 30), (EVA, 29, 0, 1), (EVA, 30, 23, 58), (EVA, 800, 12, 0)):
    play(who, days_ago, hour, minute)
play(ADAM, 2, 20, 10, kind="Audio")
# More than one page of History in one cell.
for number in range(60):
    play(EVA, 4, 7, number % 60, 60)
with db.connect() as conn:
    conn.execute("INSERT INTO items (id, name, type, is_missing) VALUES ('i1', 'Dune', 'Movie', 0)")     # without a film no Overview
    conn.execute("INSERT INTO users (id, name, is_administrator, is_disabled) VALUES (?, 'Adam', 0, 0), (?, 'Eva', 0, 0)", (ADAM, EVA))
    for number, (who, start, seconds, kind) in enumerate(plays):
        when = start.astimezone(UTC).strftime(db.TIME_FORMAT)
        conn.execute(
            "INSERT INTO playback (session_key, user_id, user_name, item_id, item_name, item_type, started_at, last_seen_at,"
            " watched_seconds, paused_seconds, is_paused, is_active, play_method, client)"
            " VALUES (?, ?, ?, 'i1', ?, ?, ?, ?, ?, 0, 0, 0, 'DirectPlay', 'Web')",
            (f"s{number}", who, NAMES[who], f"play-{number}.", kind, when, when, seconds))
    conn.commit()

accounts.create("admin", "longpassword", is_admin=True)
accounts.create("reader", "readerpass")


def sign_in(name: str, password: str) -> TestClient:
    client = TestClient(app)
    client.post("/login", data={"username": name, "password": password, "method": "local"}, follow_redirects=False)
    return client


def cells(page: str) -> list[tuple[str, str]]:
    """The linked cells of a page's grid: (address, tooltip)."""
    return [(html.unescape(address), html.unescape(tip)) for address, tip in
            re.findall(r'<a href="([^"]*weekday=[^"]*)" aria-label="[^"]*" style="[^"]*" data-tip="([^"]*)"', page)]


def listed(client: TestClient, address: str) -> set[int]:
    """The numbers of the plays History lists at the address, over all its pages."""
    found: set[int] = set()
    for page in range(1, 9):
        new = set(map(int, re.findall(r"play-(\d+)\.", client.get(f"{address}&page={page}").text))) - found
        if not new:
            break
        found |= new
    return found


def expected(who: str | None, first: datetime, last: datetime) -> dict[tuple[int, int], set[int]]:
    """What the grid is to count, computed from the plays themselves: {(weekday, hour): the plays' numbers}."""
    grid: dict[tuple[int, int], set[int]] = {}
    for number, (person, start, _seconds, kind) in enumerate(plays):
        if (who is None or person == who) and kind != "Audio" and first <= start < last + timedelta(days=1):
            grid.setdefault((start.weekday(), start.hour), set()).add(number)
    return grid


admin = sign_in("admin", "longpassword")
print("--- every cell opens the plays it counts ---")
day = timedelta(days=1)
long_ago = datetime(2000, 1, 1, tzinfo=ZONE)
two_dates = f"since={(TODAY - 9 * day).date()}&until={(TODAY - 3 * day).date()}"     # the cell of 9 days ago is there 2 and 16 days ago too
for period, first, last in (("days=7", TODAY - 6 * day, TODAY), ("days=30", TODAY - 29 * day, TODAY),
                            ("days=365", TODAY - 364 * day, TODAY), (two_dates, TODAY - 9 * day, TODAY - 3 * day),
                            ("days=0", long_ago, TODAY)):
    for path, who in ((f"/users/{ADAM}", ADAM), (f"/users/{EVA}", EVA), ("/video/overview", None)):
        links = cells(admin.get(f"{path}?{period}").text)
        wanted = expected(who, first, last)
        got = {}
        for address, tip in links:
            query = parse_qs(urlsplit(address).query)
            cell = int(query["weekday"][0]), int(query["hour"][0])
            got[cell] = listed(admin, address)
            hours = sum(plays[number][2] for number in got[cell]) / 3600
            if tip != f"{charts.DAY_NAMES[cell[0]]} {cell[1]}:00 - {charts._value_label(hours, 'h')}":
                check(False, f"{path} {period}: the cell's hours are those of its plays", (tip, hours))
        check(bool(wanted) and got == wanted, f"{path} over {period}: {len(wanted)} cells, each opens its plays",
              {cell: (got.get(cell), wanted.get(cell)) for cell in {*got, *wanted} if got.get(cell) != wanted.get(cell)})
# A stretch dragged in a chart begins and ends inside a day, and History filters by whole days: its list would hold more plays than the cell counts.
part = f"since={(TODAY - 9 * day).date()}%2018:00&until={(TODAY - 1 * day).date()}%2010:00"
for path in (f"/users/{ADAM}", "/video/overview"):
    page = admin.get(f"{path}?{part}").text
    check('class="heatmap"' in page and not cells(page), f"{path} over a part of a day: the grid stands there without links", cells(page)[:2])
empty = charts.heatmap([[0.0] * 24 for _ in range(6)] + [[0.0] * 23 + [1.0]], link="/history?kind=both")
check(empty.count("<a ") == 1 and empty.count("<i ") == 167, "only a cell with a value leads somewhere")
grid = [[0.0] * 24 for _ in range(7)]
grid[0][5], grid[3][20], grid[3][21], grid[6][0] = 1.0, 4.0, 2.0, 0.5
stops = re.findall(r'<a href="[^"]*weekday=(\d)&amp;hour=(\d+)"[^>]*? tabindex="(-?\d)"', charts.heatmap(grid, link="/history?kind=both"))
check([(d, h) for d, h, stop in stops if stop == "0"] == [("3", "20")] and len(stops) == 4,
      "one stop of Tab for the whole grid, on its highest cell: up to 168 stood between a person and the next card", stops)
check("tabindex" not in charts.heatmap(grid) and "Arrow keys" not in charts.heatmap(grid) and "Arrow keys" in charts.heatmap(grid, link="/history?kind=both"),
      "the grid with links says how to walk it, a picture has nothing to walk")
check("<a " not in charts.heatmap([[1.0] * 24]) and 'role="img"' in charts.heatmap([[1.0] * 24]), "a grid without a link stays a picture")
check('role="group"' in empty and 'role="img"' not in empty, "a grid with links is no picture: a screen reader would not find the links in one")

print("--- the filter on History ---")
busy = TODAY - 4 * day
cell = f"weekday={busy.weekday()}&hour=7"
page = admin.get(f"/history?{cell}").text
chips = re.findall(r'<span class="chip active">([^<]*)</span>', page)
check(chips == [f"{charts.DAY_NAMES[busy.weekday()]} 7:00–8:00"] and "(1)" in page, "the cell is one chip and one filter", chips)
onward = [html.unescape(a) for a in re.findall(r'(?:href|data-history-new)="(/history(?:/new)?\?[^"]*)"', page)]
check(len(onward) >= 3 and all(cell in address for address in onward), "paging and the bar of new plays keep it", onward)
check(f'name="weekday" value="{busy.weekday()}"' in page and 'name="hour" value="7"' in page, "the filter's window too")
midnight = admin.get("/history?weekday=0&hour=0").text
check('<span class="chip active">Mon 0:00–1:00</span>' in midnight and "Clear filter" in midnight.split("<table", 1)[0],
      "Monday at midnight (two noughts) is a filter as well")
everything = admin.get("/history").text
for nonsense in ("weekday=7&hour=1", "weekday=-1&hour=1", "weekday=1&hour=24", "weekday=x&hour=1", "weekday=1", "hour=1", "weekday=&hour="):
    answer = admin.get(f"/history?{nonsense}")
    check(answer.status_code == 200 and 'class="chip active"' not in answer.text
          and re.findall(r"play-\d+", answer.text) == re.findall(r"play-\d+", everything), f"{nonsense}: limits nothing")
check(admin.get(f"/history/new?{cell}").json()["count"] == 60, "the count of new plays goes by the cell")
where = "CAST(strftime('%w', p.started_at, 'localtime') AS INTEGER) = ? AND CAST(strftime('%H', p.started_at, 'localtime') AS INTEGER) = ?"
postgres = dialect.translate(where, dialect.POSTGRES)
check("strftime" not in postgres and "EXTRACT(DOW" in postgres, "PostgreSQL understands it", postgres)

print("--- who sees what ---")


def set_right(who: str, area: str, value: bool) -> None:
    db.set_setting(access.area_key(who, access.BY_KEY[area]), "1" if value else "0")
    db.forget_settings()


TITLE = "When they watch"
reader = sign_in("reader", "readerpass")
page = reader.get(f"/users/{ADAM}?days=30").text
check(TITLE in page and len(cells(page)) > 0, "a reader has the grid with links")
set_right(access.READER, "library_who", False)
page = reader.get(f"/users/{ADAM}?days=30").text
check("Adam" in page and TITLE not in page and 'class="heatmap"' not in page, "without \"who watched it\" no grid of somebody else")
page = reader.get("/video/overview?days=30").text
check("When people watch" in page and not cells(page), "and the Overview's grid leads nowhere - History is closed")
set_right(access.READER, "library_who", True)
db.set_setting("reader_anonymise", "1")
db.forget_settings()
stand_in = access.anonymise([{"user_id": ADAM}], "")[0]["user_id"]
links = cells(reader.get(f"/users/{stand_in}?days=30").text)
check(links and all(f"user_id={stand_in}&" in address and ADAM not in address for address, _tip in links),
      "with hidden names the links carry the stand-in id", links[:2])
check(listed(reader, links[0][0]) == listed(admin, links[0][0].replace(stand_in, ADAM)) != set(), "and it finds their plays")

print("--- a viewer signed in through Jellyfin ---")
with db.connect() as conn:
    conn.execute("UPDATE accounts SET jellyfin_user_id = ? WHERE username = 'reader'", (ADAM,))
    conn.commit()
db.set_setting(access.LOGIN_KEY, "1")
set_right(access.VIEWER, "overview", True)
viewer = sign_in("reader", "readerpass")
page = viewer.get(f"/users/{ADAM}?days=30").text
own = set().union(*(listed(viewer, address) for address, _tip in cells(page)))
check(TITLE in page and own == set().union(*expected(ADAM, TODAY - 29 * day, TODAY).values()), "their own grid leads to their own plays", own)
page = viewer.get("/video/overview?days=30").text
check("When people watch" in page and not cells(page), "everybody's grid has no links: History shows them only their own plays")

print(f"DONE - failures: {failures}")
sys.exit(1 if failures else 0)
