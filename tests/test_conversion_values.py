# -*- coding: utf-8 -*-
r"""Setting keys, stored values and JSON converted to English names (step 5 of the database spec).

The old shape is written as 1.8.4 and the code before the step write it - the Czech keys and values
spelled out here, not made from the map (a key the map forgot would stay unconverted and the test must
see it). What the application shows of it was measured on that code (EXPECTED_RIGHTS: what every
account and group sees, whether names are hidden, own API keys, the history, the answers of three API
keys); after the conversion this code shows exactly the same, and no old key or value is left.

Run:
    .venv/bin/python tests/test_conversion_values.py
    .venv/bin/python .superpowers/tools/test_on_pg.py tests/test_conversion_values.py
"""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))

_tmp = tempfile.mkdtemp()
os.environ["JELLYSCOPE_HOME"] = _tmp
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "conversion-values.db")
os.environ["SECRET_KEY"] = "conversion-values-test-key-long-enough"
os.environ["JELLYFIN_URL"] = "http://127.0.0.1:1"
os.environ["JELLYFIN_API_KEY"] = "x"
os.environ["JELLYSCOPE_DEMO"] = "0"

from fastapi.testclient import TestClient  # noqa: E402

from jellyscope import access, accounts, api, db, i18n, web  # noqa: E402

failures = 0


def check(condition: bool, label: str) -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label}")
    if not condition:
        failures += 1


def settings_like(pattern: str) -> list[str]:
    return [str(dict(r)["key"]) for r in db.query_all("SELECT key FROM settings WHERE key LIKE ?", (pattern,))]


print("--- permission areas, groups and API keys (database step 5, task 2) ---")
# The old shape: the groups' areas, anonymising and own keys as settings; two readers with own
# permissions (one anonymised, one explicitly not), one by the group; a root key with areas and
# the history, a disabled one, a full one. Written as the code before the step wrote it.
AREAS = ["dashboard", "prehled", "srovnani", "prave_hraje", "zebricky", "jazyky", "knihovna", "knihovna_kdo", "sit",
         "uzivatele"]
READER_GROUP = {"dashboard", "prehled", "prave_hraje", "jazyky", "knihovna"}
VIEWER_GROUP = {"prehled", "zebricky", "knihovna", "knihovna_kdo", "sit"}


def write_old(db, accounts, api):
    """Returns {name: account id}, {name: token}."""
    def sql(statement, params=()):
        with db.connect() as conn:
            conn.execute(statement, params)
            conn.commit()
    for who, enabled in (("ctenar", READER_GROUP), ("divak", VIEWER_GROUP)):
        for area in AREAS:
            sql("DELETE FROM settings WHERE key = ?", (f"{who}_vidi_{area}",))
            sql("INSERT INTO settings (key, value) VALUES (?, ?)", (f"{who}_vidi_{area}", "1" if area in enabled else "0"))
    for key, value in (("ctenar_anonymizace", "1"), ("divak_anonymizace", "0"), ("ctenar_smi_klic", "1"), ("divak_smi_klic", "0")):
        sql("DELETE FROM settings WHERE key = ?", (key,))
        sql("INSERT INTO settings (key, value) VALUES (?, ?)", (key, value))
    ids = {name: accounts.create(name, "rights-test-pw") for name in ("reader_own", "reader_open", "reader_group")}
    column = "permissions"
    with db.connect() as conn:
        if "permissions" not in conn.table_columns("accounts"):
            column = "pristup"
    sql(f"UPDATE accounts SET {column} = ? WHERE id = ?",
        (json.dumps({"oblasti": ["prehled", "knihovna", "knihovna_kdo", "dashboard"], "anonymizace": True}), ids["reader_own"]))
    sql(f"UPDATE accounts SET {column} = ? WHERE id = ?",
        (json.dumps({"oblasti": ["prehled", "sit", "uzivatele", "zebricky"], "anonymizace": False}), ids["reader_open"]))
    key_column = "may_have_key" if column == "permissions" else "smi_klic"
    sql(f"UPDATE accounts SET {key_column} = '0' WHERE id = ?", (ids["reader_own"],))
    tokens = {"full": api.create_token("full")["token"]}
    limited = api.create_token("limited")
    tokens["limited"] = limited["token"]
    perm_column, status_column = ("permissions", "status") if column == "permissions" else ("prava", "stav")
    sql(f"UPDATE api_tokens SET {perm_column} = ? WHERE id = ?",
        (json.dumps({"oblasti": ["zebricky", "knihovna"], "anonymizace": False, "historie": True}), limited["id"]))
    disabled = api.create_token("disabled")
    tokens["disabled"] = disabled["token"]
    sql(f"UPDATE api_tokens SET {status_column} = 'vypnuty' WHERE id = ?", (disabled["id"],))
    return ids, tokens


PATHS = ["/api/v1/top-items", "/api/v1/libraries", "/api/v1/users", "/api/v1/history", "/api/v1/now-playing", "/api/v1/languages"]

# The same areas by their names of today.
OLD_AREAS = ["dashboard", "overview", "comparison", "now_playing", "charts", "languages", "library", "library_who", "network",
             "users"]
# Measured on the code before the step over this state.
# /api/v1/languages (the last of PATHS) was a 404 until 27. 11. 2026: now the key with everything opens it, the
# limited one (charts and the library) and the disabled one do not.
EXPECTED_RIGHTS = {
    "reader_own": {"sees": "dashboard overview library library_who".split(), "hides": True, "key": False, "history": True},
    "reader_open": {"sees": "overview charts network users".split(), "hides": False, "key": True, "history": False},
    "reader_group": {"sees": "dashboard overview now_playing languages library".split(), "hides": True, "key": True, "history": False},
    "viewer": {"sees": "overview charts library library_who network".split(), "hides": False, "key": False, "history": True},
    "api full": [200, 200, 200, 200, 200, 200],
    "api limited": [200, 200, 403, 200, 403, 403],
    "api disabled": [403, 403, 403, 403, 403, 403],
}

db.init_db()
ids, tokens = write_old(db, accounts, api)
# An account's own key the admin disabled - stored by the code before the step as "vypnuty".
own_key = api.create_token("own disabled", account_id=ids["reader_open"])
with db.connect() as conn:
    conn.execute("UPDATE api_tokens SET status = 'vypnuty' WHERE id = ?", (own_key["id"],))
    conn.commit()
check(len(settings_like("ctenar_vidi_%")) == 10 and settings_like("ctenar_anonymizace") == ["ctenar_anonymizace"],
      "the old shape: the groups' keys under their old names")
db.init_db()
db.forget_settings()
viewer = accounts.from_jellyfin({"id": "aa11bb22cc33dd44ee55ff6677889900", "name": "Divak Jedna", "image": "", "is_admin": False})
client = TestClient(web.app)
seen: dict[str, Any] = {}
for name, account_id in {**ids, "viewer": viewer["id"]}.items():
    account = accounts.get(account_id)
    seen[name] = {"sees": [area for area in OLD_AREAS if access.account_sees(account, area)], "hides": access.hides_names(account),
                  "key": access.may_have_key(account), "history": access.sees_history(account)}
for name, token in tokens.items():
    seen[f"api {name}"] = [client.get(p, headers={"Authorization": f"Bearer {token}"}).status_code for p in PATHS]
check(seen == EXPECTED_RIGHTS, f"every account, group and key sees exactly what it did ({[k for k in EXPECTED_RIGHTS if seen.get(k) != EXPECTED_RIGHTS[k]]})")

# What came later (Music, Books, the *Arr apps, Seerr): an account with a list of its own gains nothing, the readers'
# group sees it until somebody takes it away, the viewers' group what is on by default (Area.default).
LATER = [a.key for a in access.AREAS if a.key not in OLD_AREAS and a.key != "network_origin"]
later = {name: [area for area in LATER if access.account_sees(accounts.get(account_id), area)]
         for name, account_id in {**ids, "viewer": viewer["id"]}.items()}
check(later == {"reader_own": [], "reader_open": [], "reader_group": LATER,
                "viewer": ["music", "music_insights", "books", "books_insights", "arr", "seerr"]},
      f"the areas a later version brought: no names of other people for a viewer ({later})")

old_keys = settings_like("%_vidi_%") + settings_like("%anonymizace%") + settings_like("%smi_klic%")
new_keys = settings_like("reader_sees_%") + settings_like("viewer_sees_%")
check(not old_keys and len(new_keys) == 2 * len(AREAS) and db.get_setting("reader_anonymise") == "1"
      and db.get_setting("viewer_anonymise") == "0" and db.get_setting("reader_may_have_key") == "1",
      f"the groups' settings under the new keys ({old_keys[:3]}, {len(new_keys)})")
own = {dict(r)["username"]: json.loads(dict(r)["permissions"]) for r in db.query_all(
    "SELECT username, permissions FROM accounts WHERE permissions IS NOT NULL")}
check(own.get("reader_own") == {"areas": ["overview", "library", "library_who", "dashboard"], "anonymise": True}
      and own.get("reader_open") == {"areas": ["overview", "network", "users", "charts"], "anonymise": False},
      f"the accounts' own permissions in English, anonymising kept ({own})")
keys = {dict(r)["name"]: (dict(r)["permissions"], dict(r)["status"]) for r in db.query_all("SELECT name, permissions, status FROM api_tokens")}
check(json.loads(keys["limited"][0]) == {"areas": ["charts", "library"], "anonymise": False, "history": True}
      and keys["disabled"][1] == "disabled" and keys["full"] == (None, "active"),
      f"the API keys' rights and states in English ({keys})")
accounts.create("api_page_admin", "rights-test-pw", is_admin=True)
page_client = TestClient(web.app)
page_client.post("/login", data={"username": "api_page_admin", "password": "rights-test-pw", "method": "local"})
api_page = page_client.get("/settings?section=api").text
disabled_row = next((r for r in re.findall(r"<tr>.*?</tr>", api_page, flags=re.S) if ">disabled<" in r), "")
check('action="/settings/api/token/enable"' in disabled_row and "badge warning" in disabled_row
      and 'action="/settings/api/token/disable"' not in disabled_row,
      "Settings -> API shows the disabled key as disabled, with Enable")
reader_client = TestClient(web.app)
reader_client.post("/login", data={"username": "reader_open", "password": "rights-test-pw", "method": "local"})
own_page = reader_client.get("/account").text
own_row = next((r for r in re.findall(r"<tr>.*?</tr>", own_page, flags=re.S) if "own disabled" in r), "")
check(i18n.translate("The admin disabled it. Only the admin can enable it again.") in own_row and "badge good" not in own_row,
      "My account shows the own key the admin disabled as disabled")


print("--- core cards and widths (database step 5, task 3) ---")
from jellyscope import cards  # noqa: E402

CORE_CARDS = {
    "prave_se_hraje": "now_playing", "nedavno_pridane": "recently_added", "souhrn": "summary", "dlazdice": "tiles",
    "sledovanost_po_dnech": "watching_by_day", "nejsledovanejsi": "most_watched", "nejaktivnejsi_uzivatele": "most_active_users",
    "doruceni": "delivery", "prehravace": "players", "kdy_se_sleduje": "when_watched", "zivy_tok": "live_traffic",
    "spicky_po_dnech": "peaks_by_day", "kdo_streamoval": "who_streamed", "podle_prehravace": "by_player", "odkud": "origin",
    "pomer_jazyku": "language_share", "dabing": "dubbing", "titulky": "subtitles", "jazyky_knihovny": "library_languages",
    "knihovna_celkem": "library_total", "rust_knihovny": "library_growth", "kodeky": "codecs",
    "rozliseni": "resolutions", "dynamicky_rozsah": "dynamic_range", "zj_nevyuzite": "insight_unused",
    "zj_transcodovane": "insight_transcoded", "zj_duvody": "insight_reasons", "zj_rychlost": "insight_speed",
    "zj_kvalita": "insight_quality", "zj_velke": "insight_large", "zj_knihovny": "insight_libraries",
    "zj_duplicity": "insight_duplicates", "zj_odlozene": "insight_postponed", "kdo_jazyk": "who_language",
    "kombinace": "combinations", "chybi_stopa": "missing_track", "uzivatele_graf": "users_chart",
    "uzivatele_tabulka": "users_table", "knihovny": "libraries", "sit_cisla": "network_numbers", "mapa": "map"}
WIDTHS = {"tretina": "third", "pul": "half", "cela": "full"}
cards_admin = accounts.create("cards_admin", "rights-test-pw", is_admin=True)
OLD_WIDTH = ["tretina", "pul", "cela", None]
OWN = list(CORE_CARDS)[:5][::-1]
with db.connect() as conn:
    conn.execute("DELETE FROM dashboard_layout")
    for position, key in enumerate(CORE_CARDS):
        conn.execute("INSERT INTO dashboard_layout (account_id, card_key, position, width) VALUES (NULL, ?, ?, ?)",
                     (key, position, OLD_WIDTH[position % 4]))
    for position, key in enumerate(OWN):
        conn.execute("INSERT INTO dashboard_layout (account_id, card_key, position, width) VALUES (?, ?, ?, 'pul')",
                     (cards_admin, key, position))
    conn.commit()
db.init_db()
db.forget_settings()
expected_shared = [(new, WIDTHS[OLD_WIDTH[i % 4]] if OLD_WIDTH[i % 4] else cards.BY_KEY[new].width if new in cards.BY_KEY else None)
                   for i, new in enumerate(CORE_CARDS.values())]
shared = [(card.key, card.width) for card in cards.load_layout()]
check(shared == expected_shared, f"the shared layout: all 41 cards in their order with their widths "
                                 f"({[x for x in zip(shared, expected_shared) if x[0] != x[1]][:3]}, {len(shared)})")
check([(card.key, card.width) for card in cards.load_layout(cards_admin)] == [(CORE_CARDS[k], "half") for k in OWN],
      "an own layout too")
stored = {(dict(r)["card_key"], dict(r)["width"]) for r in db.query_all("SELECT card_key, width FROM dashboard_layout")}
check(not {k for k, _ in stored} & set(CORE_CARDS) and not {w for _, w in stored} & set(WIDTHS),
      "no old card key and no old width left")
check(sorted(cards.WIDTHS) == ["full", "half", "third"] and all(card.width in cards.WIDTHS for card in cards.ALL_CARDS),
      f"the registry's widths and every card's width in English ({sorted(cards.WIDTHS)})")
db.set_setting(cards.ENABLED_KEY, "1")
db.forget_settings()
admin_client = TestClient(web.app)
admin_client.post("/login", data={"username": "cards_admin", "password": "rights-test-pw", "method": "local"})
page = admin_client.get("/dashboard").text
check('data-card="now_playing"' in page and "dash-half" in page and "dash-third" in page and "dash-full" in page
      and "dash-pul" not in page, "the dashboard draws the cards with the new keys and width classes")
# A dashboard editor still open from before the step sends the old keys and widths: they are saved under the new ones.
saved = admin_client.post("/dashboard/layout", data={"order": "prave_se_hraje:cela,souhrn:tretina,codecs:pul"},
                          follow_redirects=False)
layout_now = [(dict(r)["card_key"], dict(r)["width"]) for r in db.query_all(
    "SELECT card_key, width FROM dashboard_layout WHERE account_id IS NULL ORDER BY position")]
check(saved.status_code == 303 and layout_now == [("now_playing", "full"), ("summary", "third"), ("codecs", "half")],
      f"an old editor's layout is saved with the new keys and widths ({layout_now})")
shown = re.findall(r'show_card\("(\w+)"\)', (PROJECT / "jellyscope" / "templates" / "video" / "overview.html").read_text(encoding="utf-8"))
check(shown == list(cards.OVERVIEW) and shown[:3] == ["now_playing", "recently_added", "summary"] and set(shown) <= set(cards.BY_KEY),
      f"the Overview page asks for its cards by the new keys, in the registry's order ({shown[:3]})")

print("--- the source of the free space and the detailed map (database step 5, task 4) ---")
from jellyscope import detailed_map, formatting  # noqa: E402

TILE = {"pevnina": "M0 0L9 9", "jezera": "M1 1", "mesta": "", "reky": "M2 2", "hranice": "M3 3", "kraje": ""}
MAP = {"volne_misto_zdroj": "rucne", "mapa_podrobna_kdy": "2026-11-20T10:00:00+00:00", "mapa_podrobna_verze": "v5.1.2",
       "mapa_podrobna_format": detailed_map.FORMAT, "mapa_podrobna_dlazdic": "1",
       "mapa_podrobna_bajtu": str(len(json.dumps(TILE))), "ui_map_podklad": "kresleny"}
with db.connect() as conn:
    # A database of 1.8.x has none of the new keys.
    conn.execute("DELETE FROM settings WHERE key IN ('free_space_source', 'ui_map_base') OR key LIKE 'detailed_map_%'")
    for key, value in MAP.items():
        conn.execute("INSERT INTO settings (key, value) VALUES (?, ?)", (key, value))
    conn.execute("DELETE FROM detailed_map_tile")
    conn.execute("INSERT INTO detailed_map_tile (detail_level, x, y, content) VALUES (0, 0, 0, ?)", (json.dumps(TILE),))
    conn.commit()
db.init_db()
db.forget_settings()
check(not [k for k in MAP if settings_like(k)] and db.get_setting("free_space_source") == "manual"
      and db.get_setting("ui_map_base") == "drawn",
      f"the settings under their new keys, the words in English ({[k for k in MAP if settings_like(k)]}, "
      f"{db.get_setting('free_space_source')!r}, {db.get_setting('ui_map_base')!r})")
check(detailed_map.state()["valid"] and json.loads(detailed_map.tile(0, 0, 0) or "{}")
      == {"land": "M0 0L9 9", "lakes": "M1 1", "cities": "", "rivers": "M2 2", "borders": "M3 3", "regions": ""},
      "the downloaded map stays valid, its tiles hold the same layers under the new names (no download again)")

print("--- notifications (database step 5, task 5) ---")
import asyncio  # noqa: E402
import logging  # noqa: E402
from datetime import datetime as _when  # noqa: E402

import _old_notifications  # noqa: E402

from jellyscope import notifications  # noqa: E402

# Measured on the code before the step over this state (tests/_old_notifications.py): the channels and events
# in their order, the five messages' subjects and texts (own and default), the texts on the Settings page,
# whether a change is reported (the collector's state was "bad" already), the summary's day and the page.
EXPECTED_NOTIFY = json.loads('{"channels": [true, true, false], "events": [true, false, true], "messages": [["Sběrač stojí 12 min", "Vlastní text: timeout"], ["Jellyscope: the collector is collecting again", "The collector is back and history is being recorded again."], ["Jellyscope: running out of space", "x"], ["Jellyscope: enough space again", "The disk-full forecast is back above the threshold you set."], ["Týden v Jellyscope", ""]], "texts": [["Sběrač stojí {minutes} min", "Vlastní text: {error}"], ["", ""], ["", ""], ["", ""], ["Týden v Jellyscope", ""]], "report": [false, true, ["Jellyscope: running out of space"]], "summary_due": [true, false], "page": [true, false, true, true]}')
_old_notifications.write_old(db)


class _Capture(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(record.getMessage())


capture = _Capture()
app_log = logging.getLogger("jellyscope")
level = app_log.level
app_log.setLevel(logging.DEBUG)
app_log.addHandler(capture)
db.init_db()
app_log.removeHandler(capture)
app_log.setLevel(level)
db.forget_settings()
values = {"minutes": "12", "threshold": "45", "error": "timeout", "disk": "dev-a", "days": "9", "free": "1 GB"}
sent: list[str] = []


async def _fake_send(subject: str, text: str, **kw: Any) -> list[dict[str, Any]]:
    sent.append(subject)
    return [{"channel": "test", "ok": True, "error": ""}]       # delivered: only then the new state is stored

real_send, notifications.send = notifications.send, _fake_send
# The failed backup came after the conversion (24 Dec 2026): the old version had nothing of it to compare with.
EVENTS = [e for e in notifications.EVENTS if e != "backup"]
MESSAGES = [m for m in notifications.MESSAGES if not m.key.startswith("backup_")]
seen_notify = {
    "channels": [notifications.channel_enabled(c) for c in notifications.CHANNELS],
    "events": [notifications.event_enabled(e) for e in EVENTS],
    "messages": [list(notifications.message_text(m.key, detail="x", **values)) for m in MESSAGES],
    "texts": [[t["subject"], t["text"]] for t in notifications.texts_for_settings() if t["key"] in {m.key for m in MESSAGES}],
}
first = asyncio.run(notifications._report_change("collector", {"bad": True, "reason": "x", "values": values}, "collector_down", "collector_back"))
# The one word for all the disks ("bad") told of the one that fills first: it is not told about again.
real_space, notifications.space_state = notifications.space_state, lambda: [
    {"key": "dev-a", "disk": "dev-a", "days": 9, "free_bytes": 10**9, "per_day": 10**8}]
second = "sent" in asyncio.run(notifications._report_space())
notifications.space_state = real_space
notifications.send = real_send
# _report_change answers "" (nothing changed), "sent" or "failed" since 24. 11. 2026; what was sent is the same.
seen_notify["report"] = [bool(first), bool(second), sent]
seen_notify["summary_due"] = [notifications.summary_due(_when(2026, 11, 25, 9, 0)), notifications.summary_due(_when(2026, 11, 26, 9, 0))]
page = admin_client.get("/settings?section=notifications").text
seen_notify["page"] = ["Sběrač stojí {minutes} min" in page, _old_notifications.PASSWORD in page, "smtp.test" in page, "admin@test" in page]
check(seen_notify == EXPECTED_NOTIFY, f"the notifications send and show exactly what they did "
                                      f"({[(k, seen_notify.get(k)) for k in EXPECTED_NOTIFY if seen_notify.get(k) != EXPECTED_NOTIFY[k]]})")
check(EVENTS == ["collector", "space", "summary"]
      and [m.key for m in MESSAGES] == ["collector_down", "collector_back", "space_low", "space_ok", "summary"],
      "the events and the messages by their English names")
UNCHANGED = {"notify_smtp_enabled", "notify_smtp_host", "notify_smtp_port", "notify_smtp_tls", "notify_discord_enabled",
             "notify_discord_webhook"}
left = [k for k in _old_notifications.OLD if k not in UNCHANGED and settings_like(k)]
check(not left and db.get_setting("notify_smtp_password") == _old_notifications.PASSWORD
      and db.get_setting("notify_state_collector") == "bad" and db.get_setting("notify_text_collector_down_subject")
      == "Sběrač stojí {minutes} min" and db.get_setting("notify_summary_time") == "08:30"
      and db.get_setting("task_notifications_enabled") == "1", f"the settings under the new keys, the states in English ({left[:4]})")
kinds = {str(dict(r)["kind"]) for r in db.query_all("SELECT DISTINCT kind FROM scan_log")}
check("notifications" in kinds and "notifikace" not in kinds, f"the task's log under its new kind ({sorted(kinds)})")
check(not any(_old_notifications.PASSWORD in line for line in capture.lines) and capture.lines,
      f"the SMTP password is in no line the conversion logs ({len(capture.lines)} lines)")

print("--- the log rotation and the look of the pages (database step 5, task 5) ---")
from jellyscope import applog, seasonal  # noqa: E402
from jellyscope.web import base as web_base  # noqa: E402

LOOK = {"logrotate_dni": "9", "logrotate_pocet": "4", "_logrotate_naposledy": "2026-11-20", "ui_cas_presne": "1",
        "ui_udalosti": "0", "ui_skin": "klasicky", "dashboard_nazev": "Naše nástěnka"}
with db.connect() as conn:
    for key, value in LOOK.items():
        conn.execute("DELETE FROM settings WHERE key = ?", (key,))
        conn.execute("INSERT INTO settings (key, value) VALUES (?, ?)", (key, value))
    for key in ("logrotate_days", "logrotate_count", "_logrotate_last", "ui_exact_time", "ui_events", "dashboard_name"):
        conn.execute("DELETE FROM settings WHERE key = ?", (key,))
    conn.commit()
db.init_db()
db.forget_settings()
check(db.get_setting(applog.DAYS_KEY) == "9" and db.get_setting(applog.COUNT_KEY) == "4"
      and db.get_setting(applog.LAST_ROTATION_KEY) == "2026-11-20", "the log rotation keeps its days, count and last time")
check(formatting.exact_time() is True, "the exact time stays on")
check(seasonal.enabled() is False and web_base._skin() == "classic" and db.get_setting(cards.NAME_KEY) == "Naše nástěnka",
      "the decorations off, the classic skin, the dashboard's name")
page = admin_client.get("/settings?section=interface").text
check('data-skin="classic"' in page and 'value="classic"' in page and "Naše nástěnka" in page,
      "the pages draw the classic skin and the Settings show the choices")
check(not [k for k in LOOK if settings_like(k) and k != "ui_skin"], "no old key left")

print("--- where a stream's language comes from (database step 6) ---")
from jellyscope import i18n as _i18n  # noqa: E402

with db.connect() as conn:
    conn.execute("DELETE FROM item_streams WHERE item_id IN ('ls-1', 'ls-2', 'ls-3')")
    conn.execute("DELETE FROM items WHERE id IN ('ls-1', 'ls-2', 'ls-3')")
    for item_id in ("ls-1", "ls-2", "ls-3"):
        conn.execute("INSERT INTO items (id, name, type, is_missing, synced_at) VALUES (?, ?, 'Movie', 0, '2026-11-20 10:00:00')",
                     (item_id, f"Stream {item_id}"))
    # As the code before the step stored it: from the file name, nothing found by Jellyfin, filled in from Jellyfin.
    conn.execute("INSERT INTO item_streams (item_id, stream_index, type, language, language_source) VALUES"
                 " ('ls-1', 1, 'Audio', 'cs', 'nazev'), ('ls-2', 1, 'Audio', 'und', 'neznamy'), ('ls-3', 1, 'Audio', 'en', 'jellyfin')")
    conn.commit()
db.init_db()
sources = {dict(r)["item_id"]: dict(r)["language_source"] for r in db.query_all(
    "SELECT item_id, language_source FROM item_streams WHERE item_id IN ('ls-1', 'ls-2', 'ls-3')")}
check(sources == {"ls-1": "name", "ls-2": "unknown", "ls-3": "jellyfin"}, f"the sources of the languages in English ({sources})")
detail = admin_client.get("/item/ls-1").text
check(_i18n.translate("guessed from the name") in detail, "the item's page still marks the language guessed from the name")

print("--- the map's task and the forgettings (database step 5, task 5) ---")
from jellyscope import purge  # noqa: E402

with db.connect() as conn:
    conn.execute("DELETE FROM scan_log WHERE kind IN ('mapa', 'map')")
    conn.execute("INSERT INTO scan_log (kind, started_at, finished_at, status, message)"
                 " VALUES ('mapa', '2026-11-20 10:00:00', '2026-11-20 10:05:00', 'done', 'ok')")
    conn.execute("DELETE FROM forgettings")
    conn.execute("INSERT INTO forgettings (user_id, name, session_count, forgotten_at, backup, status)"
                 " VALUES ('u-bin', 'In the bin', 3, '2026-11-21 10:00:00', '', 'kos'),"
                 " ('u-backup', 'In a backup', 4, '2026-11-20 10:00:00', 'jellyscope-x.db', 'zaloha')")
    conn.commit()
db.init_db()
db.forget_settings()
kinds = {str(dict(r)["kind"]) for r in db.query_all("SELECT DISTINCT kind FROM scan_log")}
check("map" in kinds and "mapa" not in kinds, f"the map's task log under its new kind ({sorted(kinds)})")
statuses = {str(dict(r)["user_id"]): str(dict(r)["status"]) for r in db.query_all("SELECT user_id, status FROM forgettings")}
check(statuses == {"u-bin": "bin", "u-backup": "backup"}
      and {f["user_id"]: f["in_bin"] for f in purge.forgettings(False)} == {"u-bin": True},
      f"the forgettings' states in English, the one in the bin still is ({statuses})")
print()
print("--- an old default of a column is never relied on ---")
# The conversion renames stored values (schema_names.VALUES), but not a column's DEFAULT: SQLite cannot change it
# without rebuilding the table (and a rebuild is what loses keys). A converted database so keeps the old word as
# the default (api_tokens.status 'aktivni', forgettings.status 'kos' - found again on the user's database of 1.8.4,
# 22. 11. 2026) and an INSERT without the column would write it. Every INSERT into such a table names the column.
import ast  # noqa: E402

from jellyscope import schema_names  # noqa: E402

schema_text = (PROJECT / "jellyscope" / "schema.sql").read_text(encoding="utf-8")


def default_of(table: str, column: str) -> str | None:
    """The column's text DEFAULT in the schema, or in db.MIGRATIONS (api_tokens.status is added there)."""
    block = re.search(rf"CREATE TABLE (?:IF NOT EXISTS )?{table}\s*\((.*?)\n\);", schema_text, re.S)
    found = re.search(rf"^\s*{column}\s+[^\n]*?DEFAULT\s+'([^']*)'", block.group(1), re.M) if block else None
    found = found or re.search(r"DEFAULT\s+'([^']*)'", db.MIGRATIONS.get(table, {}).get(column, ""))
    return found.group(1) if found else None


stale = sorted((table, column) for (table, column), words in schema_names.VALUES.items()
               if default_of(table, column) in set(words.values()))
INSERT = re.compile(r"INSERT\s+(?:OR\s+\w+\s+)?INTO\s+(\w+)\s*(\(([^)]*)\))?", re.I)


def inserts_without(source: str, where: str) -> tuple[int, list[str]]:
    """How many INSERTs into a stale table the source has, and those that do not name the column."""
    seen, missing = 0, []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            for match in INSERT.finditer(node.value):
                for table, column in stale:
                    if match.group(1).lower() == table:
                        seen += 1
                        if column not in re.findall(r"\w+", match.group(3) or ""):
                            missing.append(f"{where}:{node.lineno} INSERT INTO {table} without {column}")
    return seen, missing


checked, without = 0, []
for path in sorted((PROJECT / "jellyscope").rglob("*.py")):
    seen, missing = inserts_without(path.read_text(encoding="utf-8"), str(path.relative_to(PROJECT)))
    checked, without = checked + seen, without + missing
check({("api_tokens", "status"), ("forgettings", "status")} <= set(stale),
      f"the columns whose default the conversion leaves old are known ({stale})")
check(checked >= 2 and not without, f"every INSERT into them names the column ({checked} checked, {without})")
check(inserts_without('run("INSERT INTO forgettings (user_id, name) VALUES (?, ?)")', "sample")[1] != [],
      "and an INSERT without it is found (the guard can fail)")


print("--- the sub-area of Network after the conversions above (27. 11. 2026) ---")
# Where people watch from got a sub-area of Network (27. 11. 2026): whoever saw Network sees it too, once.
api.drop_unusable_key_areas()
access.split_network_rights()
api.add_network_origin_to_keys()
db.forget_settings()
everyone = {**ids, "viewer": viewer["id"]}
check(all(access.account_sees(accounts.get(i), "network_origin") == access.account_sees(accounts.get(i), "network")
          for i in everyone.values()) and any(access.account_sees(accounts.get(i), "network") for i in everyone.values()),
      "where they watch from: exactly whoever saw Network (someone did)")

print()
print(f"DONE - failures: {failures}")
sys.exit(1 if failures else 0)
