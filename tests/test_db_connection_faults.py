# -*- coding: utf-8 -*-
"""When the database cannot be had, the outage page says why - never a fresh empty database (audit 14 Dec 2026).

A3-05: a damaged or mistyped data/database.json ("kind": "postgresql") silently started a NEW empty SQLite
database: the history seemed gone, a second one began, and /setup let the first visitor create an administrator.
A9-04: PostgreSQL unreachable at the start ended run.py with a traceback instead of the outage page.
A3-02, A3-11 (PostgreSQL only, through .superpowers/tools/test_on_pg.py): the pool's connections count days in
the application's time zone like direct ones, and a connection is checked before it is lent.

Run:
    .venv/bin/python tests/test_db_connection_faults.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))

_tmp = tempfile.mkdtemp()
os.environ["JELLYSCOPE_HOME"] = _tmp
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "data" / "jellyscope.db")
os.environ["SECRET_KEY"] = "db-connection-faults-test-key-0123456789"
os.environ["JELLYFIN_URL"] = "http://127.0.0.1:1"
os.environ["JELLYFIN_API_KEY"] = "test-key"

from jellyscope import db  # noqa: E402

failures = 0
CONFIG = Path(_tmp) / "data" / "database.json"
SQLITE_FILE = Path(os.environ["DATABASE_PATH"])


def check(condition: bool, label: str, detail: str = "") -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label} {detail if not condition else ''}")
    if not condition:
        failures += 1


def start_with(text: str | None) -> tuple[str, str]:
    """('ok' | 'unavailable' | the error's type, its text) of db.init_db() with this database.json."""
    db.close_pool()
    if text is None:
        CONFIG.unlink(missing_ok=True)
    else:
        CONFIG.parent.mkdir(parents=True, exist_ok=True)
        CONFIG.write_text(text, encoding="utf-8")
    try:
        db.database_config(reload=True)
        db.init_db()
        return "ok", ""
    except db.DatabaseUnavailable as error:
        return "unavailable", str(error)
    except Exception as error:  # noqa: BLE001 - which one it is, is the finding
        return type(error).__name__, str(error)


running_postgres = db.database_config().is_postgres
if not running_postgres:
    print("--- A3-05: an unreadable or unknown database.json ---")
    for label, text in (("not JSON", "{kind: postgres"), ("an unknown kind", json.dumps({"kind": "postgresql"})),
                        ("not an object", "[1, 2]"), ("a port of Infinity", '{"kind": "postgres", "port": Infinity}')):
        outcome, said = start_with(text)
        check(outcome == "unavailable" and "database.json" in said and not SQLITE_FILE.exists(),
              f"{label}: the outage page with the reason, no new empty database", f"({outcome}: {said[:160]})")
    outcome, _ = start_with(None)
    check(outcome == "ok" and SQLITE_FILE.exists(), "no database.json: SQLite as before")

    print("--- A9-04: PostgreSQL unreachable at the start ---")
    # Without the PostgreSQL driver (the CI installs only requirements.txt) the outage says to install it - there is
    # no server to name; that case has its own test (test_postgres_driver_advice).
    for use_pool in ((False, True) if db.psycopg_available() else ()):
        started = time.monotonic()
        outcome, said = start_with(json.dumps({"kind": "postgres", "host": "127.0.0.1", "port": 1, "database": "x",
                                               "user": "u", "password": "never-shown-password", "use_pool": use_pool}))
        check(outcome == "unavailable" and "127.0.0.1" in said and "never-shown-password" not in said,
              f"pool {'on' if use_pool else 'off'}: the outage page with where it tried, no password "
              f"({time.monotonic() - started:.0f} s)", f"({outcome}: {said[:200]})")
    CONFIG.unlink(missing_ok=True)

    print("--- the outage page recovers by itself when PostgreSQL comes up later ---")
    # Before A9-04 the driver's error ended the process and the service manager started it again until PostgreSQL
    # answered (a host's reboot with PostgreSQL up a few seconds later). Since then the outage page stayed until
    # somebody restarted the app by hand, collecting nothing (the final review of 14 Dec 2026). It tries again
    # and replaces the process once the database answers - only for an unreachable server: a failed conversion
    # tried again every half a minute would restart in a circle.
    from types import SimpleNamespace

    import uvicorn
    from starlette.testclient import TestClient

    import run as launcher
    from jellyscope import outage

    unreachable = json.dumps({"kind": "postgres", "host": "127.0.0.1", "port": 1, "database": "x", "user": "u",
                              "password": "p", "use_pool": False})
    CONFIG.write_text(unreachable, encoding="utf-8")
    db.database_config(reload=True)
    try:
        db.init_db()
        caught: Exception | None = None
    except db.DatabaseUnavailable as error:
        caught = error
    if not db.psycopg_available():
        # No driver here (the CI): the error of an unreachable server is built the way the driver's failure builds it.
        print("(no psycopg here: the unreachable server's error is made directly)")
        caught = db._unreachable(db.database_config(), OSError("connection refused"))
    check(caught is not None and getattr(caught, "retry", False), "an unreachable server is worth trying again")
    check(outage.database_answers() is False, "the probe: the unreachable server does not answer")
    CONFIG.write_text("{kind: postgres", encoding="utf-8")
    try:
        db.database_config(reload=True)
        unreadable: Exception | None = None
    except db.DatabaseUnavailable as error:
        unreadable = error
    check(unreadable is not None and not getattr(unreadable, "retry", False),
          "an unreadable database.json is not tried again (somebody has to fix it)")

    served: list[Any] = []
    real_run = uvicorn.run
    uvicorn.run = lambda application, **options: served.append(application)
    try:
        for error in (caught, unreadable):
            launcher._outage_mode(SimpleNamespace(host="127.0.0.1", port=1), error)
    finally:
        uvicorn.run = real_run
    check(len(served) == 2 and served[0].state.recheck is outage.database_answers and served[1].state.recheck is None,
          "run.py tries again only an unreachable server", f"({[getattr(a.state, 'recheck', '?') for a in served]})")

    CONFIG.unlink(missing_ok=True)
    db.database_config(reload=True)
    check(outage.database_answers() is True, "the probe: a database that opens answers")
    answers = iter([False, True])
    replaced: list[list[str]] = []
    real_execve = os.execve
    os.execve = lambda path, arguments, environment: replaced.append(list(arguments))
    try:
        with TestClient(outage.app(caught, recheck=lambda: next(answers, True), every=0.05)) as client:
            first = client.get("/")
            for _ in range(60):
                if replaced:
                    break
                time.sleep(0.05)
    finally:
        os.execve = real_execve
    check(first.status_code == 503 and "starts by itself" in first.text and len(replaced) == 1,
          f"the page says it tries again, and once the database answers the process is replaced ({replaced})")
else:
    print("--- A3-02, A3-11: the pool's connections (PostgreSQL) ---")
    os.environ["TZ"] = "Pacific/Chatham"          # a zone no server runs in by default
    db.close_pool()
    import dataclasses
    config = dataclasses.replace(db.database_config(reload=True), use_pool=True)   # test_on_pg runs without it
    db._db_config = config
    pool = db._get_pool(config)
    check(pool is not None, "the pool is up")
    with pool.connection() as raw:
        zone = raw.execute("SHOW TIME ZONE").fetchone()
    check(dict(zone).get("TimeZone") == "Pacific/Chatham", f"a pooled connection counts in the application's zone ({zone})")
    # Checked before it is lent - but only one that lay idle a while: every check is a round trip, and a page takes
    # many connections; across a network that was tens of milliseconds a page (the final review of 14 Dec 2026).
    check(getattr(pool, "_check", None) is getattr(db, "_check_if_idle", object()),
          "a connection is checked before it is lent (a restarted server's dead ones are not)")
    checked: list[bool] = []
    real_live_check = getattr(db, "_live_check", None)
    if real_live_check is not None:
        db.close_pool()
        db._db_config = dataclasses.replace(config, pool_max=1)            # the running one: a pool of its own
        pool = db._get_pool(db._db_config)                                 # one connection: always the same one lent
        db._live_check = lambda raw: (checked.append(True), real_live_check(raw))[1]
        with pool.connection() as raw:
            raw.execute("SELECT 1")
        checked.clear()
        with pool.connection() as raw:                    # returned a moment ago: lent without a round trip
            lent = raw
        quick = len(checked)
        for _ in range(100):                                # the pool resets (stamps) a returned one in its worker
            if pool.get_stats().get("pool_available") == 1:
                break
            time.sleep(0.02)
        db._returned_at[lent] -= db.CHECK_AFTER_IDLE_SECONDS + 1  # as if it lay idle longer
        with pool.connection() as raw:
            pass
        db._live_check = real_live_check
        db.close_pool()
        db._db_config = config
        pool = db._get_pool(config)
        check(quick == 0 and len(checked) == 1,
              f"one returned a moment ago goes without a check, an idle one is checked ({quick}, {len(checked)})")
    else:
        check(False, "one returned a moment ago goes without a check, an idle one is checked (no db._live_check)")
    identity = db._pool_identity(config)
    os.environ["TZ"] = "Europe/Prague"
    check(db._pool_identity(config) != identity, "another zone is another pool")
    db.close_pool()

    # A zone that looks like one but the server does not know (a typo, a newer name on older tzdata): SET TIME ZONE
    # fails, and without a rollback the connection stayed in a failed transaction - the pool threw every new one
    # away (503 everywhere), a direct one failed its every query (the final review of 14 Dec 2026).
    os.environ["TZ"] = "Europe/Nowhere"
    pool = db._get_pool(config)
    try:
        with pool.connection(timeout=8) as raw:
            answered = raw.execute("SELECT 1 AS one").fetchone()
    except Exception as exc:  # noqa: BLE001 - the failure is what is checked
        answered = repr(exc)[:120]
    check(dict(answered) == {"one": 1} if isinstance(answered, dict) else False,
          f"an unknown zone: the pool still lends working connections ({answered})")
    db.close_pool()
    db._db_config = dataclasses.replace(config, use_pool=False)
    try:
        with db.connect() as conn:
            answered = conn.execute("SELECT 1 AS one").fetchone()
    except Exception as exc:  # noqa: BLE001
        answered = repr(exc)[:120]
    check(isinstance(answered, dict) or hasattr(answered, "keys"),
          f"and a direct connection answers its queries ({answered})")
    db._db_config = None
    os.environ["TZ"] = "Europe/Prague"

print()
print(f"DONE - failures: {failures}")
sys.exit(1 if failures else 0)
