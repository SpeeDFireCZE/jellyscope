# -*- coding: utf-8 -*-
r"""PostgreSQL: a backup is Jellyscope's own and can be put back (the audit of 22 Dec 2026, A3-02, 06, 15, 16, 22).

* pg_dump 17 (the client in our image) writes "SET transaction_timeout" for an older server too, and a server before 17
  refused every backup of ours there. The page showed only the notices, not the error.
* The built-in export was read whole and sent as one query: 135 MB of it took 1.3 GB in the server. It goes in parts of
  whole statements now, in one transaction.
* A database shared with another application: its tables were in our backup (and no restore got past them), a table
  named "Series" stopped the upgrade from 1.8.
* Two backups in the same moment wrote into one file.
* The nightly rewrite left a forgotten viewer readable in the file of the bin.

The parts and the hands psql goes through are checked everywhere; the rest needs a real server:
    .venv/bin/python tests/test_restore_postgres.py
    .venv/bin/python .superpowers/tools/test_on_pg.py tests/test_restore_postgres.py
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))

_tmp = tempfile.mkdtemp()
os.environ["JELLYSCOPE_HOME"] = _tmp
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "restore-pg.db")
os.environ["SECRET_KEY"] = "restore-postgres-test-key-long-enough"
os.environ["JELLYFIN_URL"] = "http://127.0.0.1:1"
os.environ["JELLYFIN_API_KEY"] = "x"
os.environ["JELLYSCOPE_DEMO"] = "0"
os.environ["UI_LANGUAGE"] = "en"

from jellyscope import db, purge, tasks  # noqa: E402

failures = 0


def check(condition: bool, label: str) -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label}")
    if not condition:
        failures += 1


FOLDER = Path(_tmp) / "backups"
FOLDER.mkdir()
db.init_db()
db.set_settings({"backup_path": str(FOLDER), "ui_language": "en"})

print("--- the built-in export is read in parts of whole statements ---")
NASTY = ["plain", "ends a line;\n", "it's; \nINSERT INTO items VALUES ('no');\n", "''';\n", "back\\slash';\n", "\r;\n", "ř ž 🎬;\n"]
export = Path(_tmp) / "own.sql"
export.write_text(f"{tasks.OWN_BACKUP_MARKS[0]} (own export)\nSET standard_conforming_strings = on;\nBEGIN;\n\n"
                  "-- a comment's apostrophe;\nCREATE TABLE items (name TEXT);\n\n-- items\n"
                  + "".join(f"INSERT INTO items (name) VALUES ({tasks._sql_value(text)}) ON CONFLICT DO NOTHING;\n" for text in NASTY * 3)
                  + "-- items: 21 rows\n\nSELECT setval(pg_get_serial_sequence('items', 'id'), (SELECT MAX(id) FROM items));\n\nCOMMIT;\n",
                  encoding="utf-8", newline="\n")
parts = list(tasks._export_parts(export, 1))
check("".join(parts) == export.read_bytes().decode("utf-8"), "the parts together are the file, to the character")
rows = [part for part in parts if part.startswith("INSERT INTO items (name)")]
check(len(rows) == len(NASTY) * 3 - 1 and all(part.count("'") % 2 == 0 for part in parts[1:]),
      f"cut after every statement and never inside a text ({len(rows)} rows on their own of {len(NASTY) * 3}, {len(parts)} parts)")
check(len(list(tasks._export_parts(export))) == 1, "a small one goes at once")

print()
print("--- psql gets the dump from us ---")
dump = Path(_tmp) / "dump.sql"
dump.write_text("--\n-- PostgreSQL database dump\n--\n\nSET statement_timeout = 0;\nSET transaction_timeout = 0;\n"
                "CREATE TABLE public.items (id text);\n" + "x\n" * 200 + "SET transaction_timeout in the data stays\n", encoding="utf-8")
stand_in, got = Path(_tmp) / "psql.sh", Path(_tmp) / "got.sql"
stand_in.write_text(f"#!/bin/sh\ncat > {got}\nexit 0\n", encoding="utf-8")
stand_in.chmod(0o755)
real_version = tasks.server_version
for version, has_it in ((14, False), (16, False), (17, True), (18, True), (0, True)):
    tasks.server_version = lambda: version       # type: ignore[assignment]  # noqa: B023
    code, said = tasks._psql([str(stand_in)], dump, dict(os.environ))
    text = got.read_text(encoding="utf-8")
    expected = dump.read_text(encoding="utf-8") if has_it else dump.read_text(encoding="utf-8").replace("SET transaction_timeout = 0;\n", "")
    check(code == 0 and text == expected, f"a server {version or 'of an unknown version'}: the line it does not know is {'kept' if has_it else 'left out'}")
tasks.server_version = real_version
stand_in.write_text("#!/bin/sh\nexec 0<&-\ni=0\nwhile [ $i -lt 200 ]; do echo 'NOTICE:  drop cascades to a constraint' >&2; i=$((i+1)); done\n"
                    "echo 'psql:ERROR:  the disk of the server is full' >&2\nexit 3\n", encoding="utf-8")
big = Path(_tmp) / "big.sql"
big.write_bytes(b"-- a line of the dump\n" * 400_000)
code, said = tasks._psql([str(stand_in)], big, dict(os.environ))
check(code == 3 and said.endswith("the disk of the server is full") and len(said) <= 300,
      f"a psql that stops early: its code and the end of what it said ({code}, {said[-60:]!r})")


def make_backup() -> str:
    made = asyncio.run(tasks.backup_database())
    assert made["status"] == "ok", made
    return Path(made["file"]).name


def played(count: int, tag: str, name: str = "User") -> None:
    with db.connect() as conn:
        for number in range(count):
            conn.execute("INSERT INTO playback (session_key, user_id, user_name, item_id, item_name, started_at, last_seen_at,"
                         " watched_seconds, paused_seconds, is_active) VALUES (?, ?, ?, 'i', ?, '2026-01-01 00:00:00',"
                         " '2026-01-01 00:10:00', 600, 0, 0)", (f"{tag}:{number}", f"id-{name}", name, NASTY[number % len(NASTY)]))


def plays() -> int:
    return int(db.query_value("SELECT COUNT(*) FROM playback"))


if db.database_config().is_postgres:
    print()
    print("--- a real backup by pg_dump on a server that says it is a 16 ---")
    played(50, "before")
    made = make_backup()
    text = (FOLDER / made).read_text(encoding="utf-8")
    check("PostgreSQL database dump" in text[:200] and "SET transaction_timeout" in text, "it is pg_dump 17's own output")
    played(20, "after")
    # A 16 does not know the parameter; here the refusal is provoked by a name this server does not know.
    (FOLDER / made).write_text(text.replace("SET transaction_timeout = 0;", "SET transaction_timeout_unknown = 0;"), encoding="utf-8")
    result = tasks.restore_backup(made)
    db.forget_settings()
    check(result["status"] == "error" and "unrecognized configuration parameter" in result["message"] and "NOTICE" not in result["message"]
          and plays() == 70, f"what psql stopped on is in the message, the database is as it was ({result.get('message', '')[-150:]!r})")
    tasks.server_version = lambda: 16            # type: ignore[assignment]
    result = tasks.restore_backup(made)
    tasks.server_version = real_version
    db.forget_settings()
    check(result["status"] == "ok" and plays() == 50, f"on an older server the line is left out and the backup comes back ({result.get('message', 'ok')[:120]})")
    db.init_db()

    print()
    print("--- the built-in export, restored statement by statement ---")
    real_choice, real_parts = tasks._choose_pg_dump, tasks._export_parts

    def no_client() -> str:
        raise tasks.BackupError("no pg_dump here")

    tasks._choose_pg_dump = no_client            # type: ignore[assignment]
    counted: list[int] = []

    def small(source: Path, size: int = 1) -> Any:
        for part in real_parts(source, 1):
            counted.append(len(part))
            yield part

    made = make_backup()
    names = [row["item_name"] for row in db.query_all("SELECT item_name FROM playback ORDER BY id")]
    played(7, "later")
    tasks._export_parts = small                  # type: ignore[assignment]
    result = tasks.restore_backup(made)
    db.forget_settings()
    back = [row["item_name"] for row in db.query_all("SELECT item_name FROM playback ORDER BY id")]
    check(result["status"] == "ok" and back == names and len(counted) > 50,
          f"every text is back as it was ({len(back)} plays, {len(counted)} parts, {result.get('message', 'ok')[:80]})")
    db.init_db()
    broken = FOLDER / made
    lines = broken.read_text(encoding="utf-8").replace("\nCOMMIT;\n", "\nINSERT INTO no_such_table VALUES (1);\nCOMMIT;\n")
    broken.write_text(lines, encoding="utf-8", newline="\n")
    played(3, "today")
    result = tasks.restore_backup(made)
    db.forget_settings()
    check(result["status"] == "error" and "no_such_table" in result["message"] and plays() == 53,
          f"a part that fails takes everything back ({plays()} plays, {result.get('message', '')[:90]!r})")
    broken.unlink()
    tasks._choose_pg_dump, tasks._export_parts = real_choice, real_parts

    print()
    print("--- two backups in the same moment ---")

    async def both() -> list[dict[str, Any]]:
        return list(await asyncio.gather(*(tasks.backup_before_delete() for _ in range(2))))

    for _ in range(3):
        got_two = asyncio.run(both())
        files = {Path(r.get("file", "?")).name for r in got_two}
        whole = [name for name in files if tasks._pg_dump_is_whole(FOLDER / name)] if all(r["status"] == "ok" for r in got_two) else []
        check(len(files) == len(whole) == 2, f"two files, both whole ({[r['status'] for r in got_two]}, {sorted(files)})")
    result = tasks.restore_backup(sorted(files)[0])
    check(result["status"] == "ok", f"and one of them comes back ({result.get('message', 'ok')[:100]})")
    db.forget_settings()
    db.init_db()

    print()
    print("--- a database shared with another application ---")
    with db.connect() as conn:
        conn.execute('CREATE TABLE "Series" ("Id" INTEGER PRIMARY KEY, "Title" TEXT)')
        conn.execute("""INSERT INTO "Series" VALUES (1, 'theirs')""")
        conn.execute("CREATE TABLE notes_of_another_app (id INTEGER PRIMARY KEY)")
        conn.execute("CREATE VIEW \"My Grafana view\" AS SELECT started_at, user_name FROM playback")
        conn.execute("CREATE VIEW view_of_a_view AS SELECT COUNT(*) AS n FROM \"My Grafana view\"")
        conn.execute("CREATE VIEW their_view AS SELECT \"Title\" FROM \"Series\"")
    made = make_backup()
    text = (FOLDER / made).read_text(encoding="utf-8")
    check("Series" not in text and "notes_of_another_app" not in text and "their_view" not in text,
          "nothing of the other application is in our backup")
    before = plays()
    played(4, "shared")
    result = tasks.restore_backup(made)
    db.forget_settings()
    kept = db.query_value('SELECT "Title" FROM "Series"')
    counted_by_view = db.query_value("SELECT n FROM view_of_a_view") if result["status"] == "ok" else None
    check(result["status"] == "ok" and plays() == before and kept == "theirs", f"it comes back, their data untouched ({result.get('message', 'ok')[:200]!r})")
    check(counted_by_view == before, f"and the views over our tables, the administrator's own, are there again ({counted_by_view})")
    lock_view = db.query_value("SELECT COUNT(*) FROM information_schema.views WHERE table_name = 'playback_kos'")
    check(lock_view == 1, "the view that stops 1.8.x too")
    db.init_db()

    with db.connect() as conn:                   # an old name: the upgrade from 1.8.x converts, and backs up before it
        conn.execute("DROP VIEW playback_kos")
        conn.execute("ALTER TABLE api_tokens RENAME COLUMN status TO stav")
    try:
        db.init_db()
        outcome = "started"
    except db.DatabaseUnavailable as error:
        outcome = error.translated("en")
    with db.connect() as conn:
        converted = "status" in conn.table_columns("api_tokens")
    check(outcome == "started" and converted, f"the upgrade goes through ({outcome[:260]!r})")
    old_copy = next(iter(FOLDER.glob("*-before-conversion.sql")), None)
    check(old_copy is not None and "Series" not in old_copy.read_text(encoding="utf-8") and "INSERT INTO playback" in old_copy.read_text(encoding="utf-8"),
          "the backup before it has our tables and none of theirs")
    with db.connect() as conn:
        for statement in ("DROP VIEW their_view", "DROP VIEW view_of_a_view", 'DROP VIEW "My Grafana view"', 'DROP TABLE "Series"', "DROP TABLE notes_of_another_app"):
            conn.execute(statement)

    print()
    print("--- a forgotten viewer is not readable in the files after the night ---")
    WHO = "Zuzana Tajna"
    played(100, "secret", WHO)
    purge.forget_user(f"id-{WHO}", to_bin=True, backup="")
    purge.empty_bin()
    purge.finish_deferred_compaction()
    left = {}
    with db.connect() as conn:
        conn._raw.commit()
        conn._raw.autocommit = True
        conn.execute("CHECKPOINT")
        for row in conn.execute("SELECT relname AS n, pg_relation_filepath(oid) AS p FROM pg_class WHERE relname IN ('playback', 'playback_bin')").fetchall():
            data = bytes(conn.execute("SELECT pg_read_binary_file(?) AS b", (row["p"],)).fetchone()["b"])
            if WHO.encode() in data:
                left[row["n"]] = data.count(WHO.encode())
        conn._raw.autocommit = False
    check(not left, f"neither among the plays nor in the bin ({left})")
else:
    print("      (the rest is checked on PostgreSQL)")

print()
print(f"DONE - failures: {failures}")
sys.exit(1 if failures else 0)
