# -*- coding: utf-8 -*-
r"""What 1.8.4 had under an old name - in its database, its addresses and its forms - is known here, every single one.

The other tests of the conversion make the old database by turning the map (jellyscope/schema_names.py) around. An entry
missing from the map is then missing on both sides, and all of them pass over it. Here the old names are data taken from
the release itself (tests/names_1_8_4.json): the statements its own code makes the database with, every setting key with
its name of today (null = the setting is no more), the parameters of its addresses and the fields of its forms.

A) a database of 1.8.4 opened here has the tables, columns, indexes and views of a new one, nothing beside them;
B) every setting is under its name of today with its value;
C) an old parameter in a bookmark is redirected, a form of a page from before the update is refused, a form with names that
   have not changed is not;
D) an entry taken out of the map is noticed.

On SQLite: the statements are SQLite's, the names are the same on PostgreSQL.

Run:
    .venv/bin/python tests/test_conversion_names.py
"""
from __future__ import annotations

import dataclasses
import json
import os
import sqlite3
import sys
import tempfile
from pathlib import Path
from typing import Any

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))

_tmp = tempfile.mkdtemp()
os.environ["JELLYSCOPE_HOME"] = _tmp
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "new.db")
os.environ["SECRET_KEY"] = "conversion-names-test-key-long-enough"
os.environ["JELLYFIN_URL"] = "http://127.0.0.1:1"
os.environ["JELLYFIN_API_KEY"] = "x"
os.environ["JELLYSCOPE_DEMO"] = "0"

from jellyscope import config, db, legacy_urls, schema_names  # noqa: E402

RELEASE: dict[str, Any] = json.loads((PROJECT / "tests/names_1_8_4.json").read_text(encoding="utf-8"))
failures = 0


def check(condition: bool, label: str) -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label}")
    if not condition:
        failures += 1


def opened(name: str, release: dict[str, Any] | None = None) -> Path:
    """A database file after a start of this code: a new one, or one 1.8.4 made (its statements and settings)."""
    path = Path(_tmp) / f"{name}.db"
    if release:
        with sqlite3.connect(path) as raw:
            for statement in release["statements"]:
                raw.execute(statement)
            raw.executemany("INSERT INTO settings (key, value) VALUES (?, ?)", [(key, f"value of {key}") for key in release["settings"]])
            raw.execute("INSERT INTO settings (key, value) VALUES ('backup_path', ?) ON CONFLICT (key) DO UPDATE SET value = excluded.value",
                        (str(Path(_tmp) / "backups"),))
    os.environ["DATABASE_PATH"] = str(path)
    config.load_config(reload=True)
    db.database_config(reload=True)
    db.init_db()
    return path


def names_in(path: Path) -> set[str]:
    """Every table, view, index and column of the file: "items", "items.name", "index idx_items_tmdb"."""
    with sqlite3.connect(path) as raw:
        found = set()
        for kind, name in raw.execute("SELECT type, name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'").fetchall():
            found.add(f"{kind} {name}")
            if kind == "table":
                found |= {f"{name}.{row[1]}" for row in raw.execute(f"PRAGMA table_info({name})")}
    return found


def left_behind(name: str) -> tuple[list[str], list[str]]:
    """(names a converted database of 1.8.4 has and a new one has not, settings that are not where they belong)."""
    path = opened(name, RELEASE)
    with sqlite3.connect(path) as raw:
        stored = dict(raw.execute("SELECT key, value FROM settings").fetchall())
    lost = [old for old, new in RELEASE["settings"].items()
            if old != "backup_path" and (old != new and old in stored or new and stored.get(new) != f"value of {old}")]
    return sorted(names_in(path) ^ NEW), lost


if db.database_config().is_postgres:
    print("The statements are SQLite's - skipped on PostgreSQL.")
    print("DONE - failures: 0")
    sys.exit(0)

NEW = names_in(opened("new"))
OLD_TABLES = {statement.split("(")[0].split()[2] for statement in RELEASE["statements"] if statement.startswith("CREATE TABLE")}

print("--- A) and B) the database ---")
check(len(OLD_TABLES) == 16 and {"mapa_dlazdice", "zapomenuti", "playback_kos"} <= OLD_TABLES, f"the tables of 1.8.4 ({len(OLD_TABLES)})")
names, lost = left_behind("old")
check(not names, f"a converted database has the tables, columns, indexes and views of a new one ({names[:6]})")
check(not lost and sum(old != new for old, new in RELEASE["settings"].items()) > 60,
      f"every one of the {len(RELEASE['settings'])} settings is under its name of today with its value ({lost[:6]})")

print("--- C) addresses and forms ---")
unknown = [old for old, new in RELEASE["parameters"].items() if legacy_urls.legacy_query(f"{old}=5&kind=movies") != f"{new}=5&kind=movies"]
check(len(RELEASE["parameters"]) == 15 and not unknown, f"every old parameter leads to its new name ({unknown})")
unknown = [name for name in RELEASE["old_fields"] if legacy_urls.stale_fields(["account_id", name]) != [name]]
check(len(RELEASE["old_fields"]) > 45 and not unknown, f"a form with any of the {len(RELEASE['old_fields'])} old fields is of a page from before the update ({unknown})")
refused = legacy_urls.stale_fields(RELEASE["same_fields"])
check(len(RELEASE["same_fields"]) > 50 and not refused, f"a form with the names that stayed is not ({refused})")

print("--- D) a hole in the map shows ---")
whole = schema_names.TABLES
for table, column in (("library_snapshot", "volne_misto"), ("zapomenuti", "zapomenuto_v")):
    schema_names.TABLES = tuple(dataclasses.replace(t, columns={o: n for o, n in t.columns.items() if (t.old, o) != (table, column)}) for t in whole)
    names, _lost = left_behind(f"without-{column}")
    check(any(name.endswith(f".{column}") for name in names), f"without the column {table}.{column} ({names})")
schema_names.TABLES = tuple(dataclasses.replace(t, indexes={}) for t in whole)
names, _lost = left_behind("without-indexes")
check("index idx_playback_item_cas" in names, f"without the indexes ({names})")
schema_names.TABLES = whole
settings = schema_names.SETTING_KEYS
schema_names.SETTING_KEYS = {old: new for old, new in settings.items() if "misto_obnova" not in old}
_names, lost = left_behind("without-a-message")
check(lost == ["notify_text_misto_obnova_predmet", "notify_text_misto_obnova_text"], f"without a message's own text ({lost})")
schema_names.SETTING_KEYS = settings

print()
print("DONE - failures:", failures)
sys.exit(1 if failures else 0)
