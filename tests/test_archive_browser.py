# -*- coding: utf-8 -*-
"""The removed library, merging its archive and the offered title in a real browser (dev only: needs Chrome).

What no other test sees: whether the tile, the page and the window fit a phone, whether the window opens, asks and merges by
real clicks, and whether the title offered on an archived title's page is really chosen (static/js/app.js).

Run:
    .venv/bin/python tests/test_archive_browser.py [folder for screenshots]
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import sys
import tempfile
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))
sys.path.insert(0, str(PROJECT / "tests"))

_tmp = tempfile.mkdtemp()
os.environ["JELLYSCOPE_HOME"] = _tmp
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "browser.db")
os.environ["SECRET_KEY"] = "archive-browser-test-key-long-enough-012"
os.environ["JELLYFIN_URL"] = "http://127.0.0.1:1"
os.environ["JELLYFIN_API_KEY"] = "test-key"

failures = 0


def check(condition: bool, label: str) -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label}")
    if not condition:
        failures += 1


try:
    import _browser  # noqa: E402 - dev only (not in prod)
except ImportError:
    _browser = None

if _browser is None or not _browser.is_available():
    print("Chrome or websockets are not here - skipped.")
    print("DONE - failures: 0")
    sys.exit(0)

import websockets  # noqa: E402

from jellyscope import accounts, db, web  # noqa: E402

db.init_db()
db.set_setting("ui_language", "cs")                      # the longest words
accounts.create("admin", "longpassword", is_admin=True)
SERIES = "Velmi dlouhý název seriálu, který se na úzký telefon nevejde ani na dva řádky"
with db.connect() as conn:
    conn.execute("INSERT INTO libraries (id, name, missing_runs) VALUES ('uhd', 'Filmy a seriály ve 4K', 2), ('hd', 'Filmy', 0), ('kids', 'Dětské', 0), ('ten', 'Kids Shows', 0), ('twelve', 'Dokumentární', 0), ('two', 'Movies in 4K', 0)")
    for n in range(40):
        for library, gone in (("uhd", 1), ("hd", 0)):
            conn.execute("INSERT INTO items (id, name, type, library_id, is_missing, tmdb_id, production_year, size_bytes) VALUES (?, ?, 'Movie', ?, ?, ?, 2021, 1000000000)",
                         (f"{library}-{n}", f"Film číslo {n}", library, gone, str(n)))
            conn.execute("INSERT INTO items (id, name, type, library_id, is_missing, series_id, series_name, parent_index_number, index_number) VALUES (?, ?, 'Episode', ?, ?, ?, ?, 1, ?)",
                         (f"{library}-e{n}", f"Díl {n}", library, gone, f"{library}-s", SERIES, n))
        conn.execute("INSERT INTO playback (session_key, user_id, user_name, item_id, item_name, item_type, started_at, last_seen_at, watched_seconds, is_active)"
                     " VALUES (?, 'u1', 'Jana', ?, 'x', 'Movie', '2026-01-01 10:00:00', '2026-01-01 11:00:00', 3000, 0)", (f"p{n}", f"uhd-{n}"))
    conn.execute("INSERT INTO items (id, name, type, library_id, is_missing) VALUES ('uhd-only', 'Jen ve 4K', 'Movie', 'uhd', 1)")
    conn.execute("INSERT INTO items (id, name, type, library_id, is_missing, tmdb_id, production_year) VALUES ('kids-1', 'Film číslo 1', 'Movie', 'kids', 0, '1', 2021)")
    conn.commit()

SHOTS = Path(sys.argv[1]) if len(sys.argv) > 1 else None
ARCHIVE = "/library/uhd?tab=media&archived=1"
OVERFLOW = "document.documentElement.scrollWidth - document.documentElement.clientWidth"
INSIDE = ("(() => { const d = document.querySelector('#modal-merge').getBoundingClientRect();"
          " return d.left >= 0 && d.right <= innerWidth && d.top >= 0 && d.bottom <= innerHeight; })()")


async def run() -> None:
    address, server = _browser.start_app(web.app)
    cookies = _browser.sign_in(address, "admin", "longpassword")
    chrome, devtools = await _browser.open_chrome()
    try:
        async with websockets.connect(devtools, max_size=None) as ws:
            page = _browser.Browser(ws, address)
            await page.enable()
            for name, value in cookies:
                await page.command("Network.setCookie", name=name, value=value, url=address)

            async def shot(name: str) -> None:
                if SHOTS:
                    answer = await page.command("Page.captureScreenshot", format="png")
                    (SHOTS / f"{name}.png").write_bytes(base64.b64decode(answer["data"]))

            for width, height, phone in ((390, 844, True), (768, 1024, True), (1280, 860, False)):
                await page.command("Emulation.setDeviceMetricsOverride", width=width, height=height, deviceScaleFactor=1, mobile=phone)
                await page.go("/library")
                check(await page.js("!!document.querySelector('.lib-card-removed .lib-cover-badge')") and await page.js(OVERFLOW) <= 0,
                      f"{width}px: the tile of the removed library, nothing sticks out ({await page.js(OVERFLOW)})")
                cut = await page.js("[].filter.call(document.querySelectorAll('.lib-cover-name'), (e) => { const n = e.getBoundingClientRect(), c = e.closest('.lib-cover').getBoundingClientRect();"
                                    " return n.top < c.top || n.bottom > c.bottom || e.scrollWidth > c.width; }).map((e) => e.textContent)")
                check(cut == [], f"{width}px: every library's name fits its cover ({cut})")
                await shot(f"library-{width}")
                await page.go(ARCHIVE)
                check(await page.js(OVERFLOW) <= 0 and await page.js("!!document.querySelector('.removed-library')"), f"{width}px: its page")
                await shot(f"page-{width}")
                await page.js("document.querySelector('[data-modal=\"modal-merge\"]').click()")
                await asyncio.sleep(0.3)
                await page.js("document.querySelectorAll('#modal-merge details').forEach(d => { d.open = true; })")
                await asyncio.sleep(0.2)
                wide = await page.js("(() => { const b = document.querySelector('#modal-merge .modal-body'); return b.scrollWidth - b.clientWidth; })()")
                check(await page.js("document.querySelector('#modal-merge').open") and await page.js(INSIDE) and wide <= 0,
                      f"{width}px: the window fits, long names wrap ({wide})")
                await shot(f"merge-{width}")

            print("--- by keyboard and by clicks ---")
            await page.go("/item/uhd-0")
            await page.js("document.querySelector('[data-modal=\"modal-assign\"]').click()")
            await asyncio.sleep(0.3)
            chosen = await page.js("(() => { const f = document.querySelector('#modal-assign form[data-assignment]'); return JSON.stringify({ target: f.querySelector('[name=target]').value,"
                                   " off: f.querySelector('[data-assignment-confirm]').disabled, text: f.querySelector('.target-picker-chosen strong').textContent }); })()")
            check(json.loads(chosen) == {"target": "hd-0", "off": False, "text": "Film číslo 0 (2021)"}, f"the same title in the other library is chosen, one click assigns it ({chosen})")
            await shot("item")
            await page.js("document.querySelector('#modal-assign .target-picker-chosen button').click()")
            check(await page.js("document.querySelector('#modal-assign [data-assignment-confirm]').disabled && !document.querySelector('#modal-assign input[type=search]').hidden"),
                  "it can be cleared and another one searched for")
            asked: list[str] = []
            await page.go(ARCHIVE)
            for answer in (False, True):
                await page.js(f"window.confirm = (text) => {{ sessionStorage.asked = text; return {str(answer).lower()}; }}")
                await page.js("document.querySelector('[data-modal=\"modal-merge\"]').click()")
                await page.js("document.querySelector('#modal-merge .merge-target form button').click()")
                await asyncio.sleep(2.5 if answer else 0.5)
                asked.append(await page.js("sessionStorage.asked || ''"))
                left = int(db.query_value("SELECT COUNT(*) FROM items WHERE library_id = 'uhd'") or 0)
                check(left == (1 if answer else 81), f"{'Yes' if answer else 'No'} in the question: {left} archived titles left")
            check("Filmy" in asked[0], f"the question names the library ({asked[0]!r})")
            text = await page.js("document.body.innerText")
            check("Sloučeno s knihovnou Filmy" in text and "ručně" in text, "the page says what moved and that the rest is for assigning by hand")
            await shot("merged")
            check(not page.js_errors and not page.csp, f"no error of the scripts and no violation of the CSP ({page.js_errors[:2]}, {page.csp[:2]})")
    finally:
        chrome.kill()
        server.should_exit = True


asyncio.run(run())
print()
print(f"DONE - failures: {failures}")
sys.exit(1 if failures else 0)
