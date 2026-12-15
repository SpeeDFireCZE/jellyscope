# -*- coding: utf-8 -*-
"""Pages and accessibility: findings of the audit of 14 Dec 2026 (A7-02, A7-03, accessibility X2-X5).

A7-02 History's custom period with a time in 'since' ("2026-12-13 00:01", the shape of a chart selection) dropped
      the whole first day on SQLite (a text compared with a date); History works in whole days.
A7-03/X2 the sign-in, code sign-in, first-run and error pages said lang="cs" over English text (a default from the
      Czech-first days) - a screen reader read English with Czech pronunciation. They say the language they show.
X3 the sign-in pages had no <main> landmark and no level-one heading.
X4 the Music and Books overviews had no level-one heading.
X5 the table window's heading was empty until opened.
A7-01 the self-refreshing cards and "Flowing right now" sent the session cookie back as it was when they started
      (undoing a change another tab made meanwhile), and every partial used up a message waiting for the next page.

Run:
    .venv/bin/python tests/test_pages_audit_fixes.py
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
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "pages-audit.db")
os.environ["SECRET_KEY"] = "pages-audit-fixes-test-key-0123456789ab"
os.environ["JELLYFIN_URL"] = "http://127.0.0.1:1"
os.environ["JELLYFIN_API_KEY"] = "test-key"

from fastapi.testclient import TestClient  # noqa: E402

from jellyscope import accounts, db, web  # noqa: E402

failures = 0


def check(condition: bool, label: str, detail: str = "") -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label} {detail if not condition else ''}")
    if not condition:
        failures += 1


def lang(html: str) -> str:
    found = re.search(r"<html[^>]*\blang=\"([^\"]*)\"", html)
    return found.group(1) if found else "?"


db.init_db()
with db.connect() as conn:
    for library_id, name, kind in (("lib-v", "Films", "movies"), ("lib-m", "Music", "music"), ("lib-b", "Books", "books")):
        conn.execute("INSERT INTO libraries (id, name, collection_type) VALUES (?, ?, ?)", (library_id, name, kind))
    # A section shows with something in it: a film, a track, a book.
    conn.execute("INSERT INTO items (id, name, type, is_missing) VALUES ('film-1', 'Dune', 'Movie', 0)")
    conn.execute("INSERT INTO music_track (id, name) VALUES ('track-1', 'Song')")
    conn.execute("INSERT INTO book (id, name, missing) VALUES ('book-1', 'Novel', 0)")
    conn.commit()
anonymous = TestClient(web.app)

print("--- X2/A7-03 the language the page says ---")
setup = anonymous.get("/setup").text
check(lang(setup) == "en" and "Create an administrator account" in setup, f"the first run: lang=en over English ({lang(setup)})")
accounts.create("boss", "longpassword", is_admin=True)
login = anonymous.get("/login").text
check(lang(login) == "en", f"the sign-in: lang=en over English ({lang(login)})")
admin = TestClient(web.app)
admin.post("/login", data={"username": "boss", "password": "longpassword"})
missing = admin.get("/users/nobody-at-all")
check(missing.status_code == 404 and lang(missing.text) == "en", f"an error page: lang=en ({lang(missing.text)})")
db.set_setting("ui_language", "cs")
db.forget_settings()
czech = anonymous.get("/login").text
check(lang(czech) == "cs" and "Přihlásit" in czech, f"in Czech it says cs ({lang(czech)})")
db.set_setting("ui_language", "en")
db.forget_settings()

print("--- X3 landmarks and headings of the sign-in pages ---")
for name, html in (("sign-in", anonymous.get("/login").text), ("first run", setup)):
    check("<main" in html and "<h1" in html, f"{name}: a <main> landmark and a level-one heading")
error_page = admin.get("/users/nobody-at-all").text
check("<main" in error_page, "an error page: a <main> landmark")
quick = (PROJECT / "jellyscope" / "templates" / "login_quick.html").read_text(encoding="utf-8")
check("<main" in quick and "<h1" in quick, "the code sign-in: a <main> landmark and a level-one heading")
check(".visually-hidden" in (PROJECT / "jellyscope" / "static" / "style.css").read_text(encoding="utf-8"),
      "a heading for screen readers only has its class")

print("--- X4 the overviews' level-one heading ---")
for address in ("/music/overview", "/books/overview", "/video/overview"):
    page = admin.get(address)
    check(page.status_code == 200 and "<h1" in page.text, f"{address}: a level-one heading ({page.status_code})")

print("--- X5 the table window's heading ---")
macros = (PROJECT / "jellyscope" / "templates" / "_macros.html").read_text(encoding="utf-8")
check(re.search(r'<h2 id="table-window-title">\s*</h2>', macros) is None, "the table window's heading is not empty")

print("--- A7-02 History's custom period counts whole days ---")
with db.connect() as conn:
    conn.execute("INSERT INTO playback (session_key, user_id, item_id, item_name, started_at, last_seen_at, watched_seconds)"
                 " VALUES ('h1', 'u', 'i', 'Film', '2026-12-13 10:00:00', '2026-12-13 11:00:00', 3600)")
    conn.commit()
page = admin.get("/history", params={"period": "custom", "since": "2026-12-13 00:01", "until": "2026-12-13"}).text
check("Film" in page, "a start with a time keeps its whole day (SQLite compared it as text)")

print("--- A7-01 a partial leaves the session alone ---")
fetch = {"X-Requested-With": "fetch"}
for address in ("/partials/cards?keys=summary", "/partials/network-live?days=7"):
    answer = admin.get(address, headers=fetch)
    check(answer.status_code == 200 and "set-cookie" not in answer.headers,
          f"{address}: no cookie sent back ({answer.status_code}, {answer.headers.get('set-cookie', '')[:40]})")
# A message for the next page, without following the redirect (the page would take it at once).
admin.post("/account/language", data={"ui_language": "en"}, follow_redirects=False)
for address in ("/partials/cards?keys=summary", "/partials/recently-added", "/partials/network-live?days=7"):
    admin.get(address, headers=fetch)
check("Language saved." in admin.get("/account").text,
      "the message waits for the page it was meant for, partials do not use it up")

print()
print(f"DONE - failures: {failures}")
sys.exit(1 if failures else 0)
