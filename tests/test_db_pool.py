# -*- coding: utf-8 -*-
"""The PostgreSQL connection pool: TCP keepalive, its ceiling, a full pool answers 503, its state (6. 12. 2026).

On SQLite none of it may show: no pool, no field, no state line. On PostgreSQL (tools/test_on_pg.py) the real pool
is checked: its connections carry keepalive, its size is the configured ceiling, a changed ceiling makes a new pool,
and a request that finds every connection taken gets 503 instead of 500.

Run:
    .venv/bin/python tests/test_db_pool.py
    .venv/bin/python .superpowers/tools/test_on_pg.py tests/test_db_pool.py
"""
from __future__ import annotations

import dataclasses
import json
import os
import sys
import tempfile
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))
sys.path.insert(0, str(PROJECT / "tests"))

if "JELLYSCOPE_HOME" not in os.environ:          # test_on_pg.py sets it (a database.json for PostgreSQL)
    _tmp = tempfile.mkdtemp()
    os.environ["JELLYSCOPE_HOME"] = _tmp
    os.environ["DATABASE_PATH"] = str(Path(_tmp) / "db-pool.db")
os.environ.setdefault("SECRET_KEY", "db-pool-test-key-long-enough-0123456789")
os.environ["JELLYFIN_URL"] = "http://127.0.0.1:1"
os.environ["JELLYFIN_API_KEY"] = "test-key"
os.environ["JELLYSCOPE_DEMO"] = "0"

from jellyscope import db, dialect  # noqa: E402

failures = 0


def check(condition: bool, label: str, detail: str = "") -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label} {detail if not condition else ''}")
    if not condition:
        failures += 1


db.init_db()
running = db.database_config()
ON_PG = running.is_postgres
print(f"--- running on {'PostgreSQL' if ON_PG else 'SQLite'} ---")

print("--- the ceiling in the configuration ---")
check(dialect.DatabaseConfig().pool_max == 8, "the default ceiling is 8")
old_file = {"kind": "postgres", "host": "h", "database": "d", "user": "u", "password": "p", "use_pool": True}
check(dialect.DatabaseConfig.from_dict(old_file).pool_max == 8, "a database.json from before has 8")
twelve = dataclasses.replace(dialect.DatabaseConfig.from_dict(old_file), pool_max=12)
check(twelve.to_dict()["pool_max"] == 12 and dialect.DatabaseConfig.from_dict(twelve.to_dict()).pool_max == 12,
      "the ceiling survives saving and reading")
for nonsense, kept in ((0, 1), (500, 100), ("x", 8), (None, 8)):
    check(dialect.DatabaseConfig.from_dict({**old_file, "pool_max": nonsense}).pool_max == kept,
          f"a stored {nonsense!r} reads as {kept}")
check(db._pool_identity(twelve) != db._pool_identity(dataclasses.replace(twelve, pool_max=8)),
      "a changed ceiling is another pool")

print("--- keepalive ---")
check(db.KEEPALIVE == {"keepalives": 1, "keepalives_idle": 30, "keepalives_interval": 10, "keepalives_count": 3},
      "TCP keepalive: a dead connection is known within about a minute")

if not ON_PG:
    check(db._get_pool(running) is None and db.pool_stats() is None, "SQLite: no pool, no state")
else:
    # test_on_pg.py writes use_pool false (one connection at a time); here the pool is the point.
    running = db._db_config = dataclasses.replace(running, use_pool=True)
    pool = db._get_pool(running)
    check(pool is not None and all(pool.kwargs.get(k) == v for k, v in db.KEEPALIVE.items()),
          "the pool's connections carry keepalive", f"({pool and pool.kwargs})")
    check(pool.max_size == running.pool_max == 8, f"the pool's size is the ceiling ({pool.max_size})")
    with db.connect() as conn:
        conn.execute("SELECT 1")
        stats = db.pool_stats()
        check(stats is not None and stats["used"] >= 1 and stats["open"] >= stats["used"] and stats["max"] == 8,
              f"the state: in use, open, the ceiling ({stats})")
    with db._open_raw(running) as raw:
        params = raw.info.get_parameters()
        check(params.get("keepalives") == "1" and params.get("keepalives_idle") == "30",
              "a direct connection (no pool) carries keepalive too", f"({ {k: params.get(k) for k in db.KEEPALIVE} })")
    db._db_config = dataclasses.replace(running, pool_max=3)
    smaller = db._get_pool(db.database_config())
    check(smaller is not pool and smaller.max_size == 3, "a changed ceiling makes a new pool of that size")
    db._db_config = dataclasses.replace(running, use_pool=False)
    check(db._get_pool(db.database_config()) is None and db.pool_stats() == {"pool": False},
          "the pool switched off: the state says so")
    db._db_config = dataclasses.replace(running, use_pool=False)
    db.close_pool()


print("--- a full pool answers 503 'busy', never 500 ---")
from fastapi.testclient import TestClient  # noqa: E402

from jellyscope import web  # noqa: E402

try:
    from psycopg_pool import PoolTimeout
except ImportError:                       # the library is optional: without it there is no pool to fill
    PoolTimeout = None

if PoolTimeout is not None:
    def _full_pool():
        raise PoolTimeout("couldn't get a connection after 10.00 sec")

    web.app.add_api_route("/test-busy-page", _full_pool)
    web.app.add_api_route("/test-busy-db", lambda: {"n": db.query_value("SELECT 1")})

    def _full_pool_any(rest: str):
        raise PoolTimeout("couldn't get a connection after 10.00 sec")

    web.app.add_api_route("/test-busy-any/{rest:path}", _full_pool_any)
    web.app.add_api_route("/api/test-busy", _full_pool)
    client = TestClient(web.app, raise_server_exceptions=False)
    page = client.get("/test-busy-page", headers={"Accept-Language": "cs"})
    check(page.status_code == 503 and page.headers.get("retry-after") == "10", "a page: 503 with Retry-After 10",
          f"({page.status_code} {page.headers.get('retry-after')})")
    check("Jellyscope má plno: všechna spojení do databáze jsou obsazená. Zkus to za chvilku znovu." in page.text
          and "Jellyscope is busy: every connection to the database is taken. Try again in a moment." in page.text,
          "...the sentence in the browser's language and in English", f"({page.text[:300]})")
    check("sidebar" not in page.text and "/static/" not in page.text, "...a page of its own, no side panel, no asset")
    check(page.headers.get("x-frame-options") == "SAMEORIGIN" and "content-security-policy" in page.headers,
          "...with the security headers (the strict ones, no setting read)")
    api_answer = client.get("/api/test-busy")
    check(api_answer.status_code == 503 and api_answer.json() == {"error": "busy"}
          and api_answer.headers.get("retry-after") == "10", "the API: 503 {\"error\": \"busy\"}",
          f"({api_answer.status_code} {api_answer.text[:120]})")

    def _broken():
        raise RuntimeError("another error")

    web.app.add_api_route("/test-other-error", _broken)
    check(client.get("/test-other-error").status_code == 500, "another uncaught error stays a 500")

    if ON_PG:
        # The real thing: a pool of one connection, held here; a page that needs the database waits its 10 s.
        db._db_config = dataclasses.replace(running, use_pool=True, pool_max=1)
        db.close_pool()
        import time  # noqa: E402

        db.forget_settings()             # the worst case: no setting in memory, every read needs a connection
        with db.connect() as held:
            held.execute("SELECT 1")
            started = time.monotonic()
            busy = client.get("/login")
            waited = time.monotonic() - started
        # One wait, not two: nothing on the way out reads the database again (the security headers did).
        check(busy.status_code == 503 and "busy" in busy.text and 9 <= waited < 15,
              f"PostgreSQL, a pool of one held: a page waits its 10 s and gets 503 ({busy.status_code}, {waited:.1f} s)")
        check(client.get("/login").status_code == 200, "...and with the connection back the page opens")
        db._db_config = dataclasses.replace(running, use_pool=False)
        db.close_pool()
else:
    print("SKIPPED  psycopg_pool is not installed")


print("--- a database that cannot be reached without a pool: the same page, not a bare 500 ---")
# Only the pool's timeout was turned into the page. With "Use a connection pool" unticked (or without its library) an
# outage was "Internal Server Error" on every page and style sheet for as long as it lasted (22. 12. 2026, A2-18).
real_open = db._open_raw


def _gone(config):
    raise db._unreachable(config, OSError("connection refused"))


client = TestClient(web.app, raise_server_exceptions=False)
db._open_raw = _gone
db.forget_settings()
try:
    page, api_answer = client.get("/login", headers={"Accept-Language": "cs"}), client.get("/api/v1/summary", headers={"Authorization": "Bearer x"})
finally:
    db._open_raw = real_open
    db.forget_settings()
check(page.status_code == 503 and page.headers.get("retry-after") == "10" and "Jellyscope cannot reach its database" in page.text,
      "a page says that the database cannot be reached", f"({page.status_code} {page.text[:200]})")
check(api_answer.status_code == 503 and api_answer.json() == {"error": "database_unavailable"}, "the API too", f"({api_answer.status_code} {api_answer.text[:120]})")

print("--- the ceiling in Settings -> Database, the pool's state ---")
import logging  # noqa: E402
import re  # noqa: E402

from jellyscope import accounts  # noqa: E402

LOGGED: list[str] = []
catcher = logging.Handler(logging.INFO)
catcher.emit = lambda record: LOGGED.append(record.getMessage())  # type: ignore[method-assign]
logging.getLogger("jellyscope").addHandler(catcher)
logging.getLogger("jellyscope").setLevel(logging.INFO)
accounts.create("boss", "longpassword", is_admin=True)
admin = TestClient(web.app)
admin.post("/login", data={"username": "boss", "password": "longpassword"})


def saved_file() -> dict:
    return json.loads((Path(os.environ["JELLYSCOPE_HOME"]) / "data" / "database.json").read_text(encoding="utf-8"))


def send(**fields: str) -> str:
    base = {"kind": "postgres" if ON_PG else "sqlite", "sqlite_path": running.path, "pg_host": running.host,
            "pg_port": str(running.port), "pg_database": running.database, "pg_user": running.user, "pg_password": "",
            "pg_use_pool": "1", "action": "save"}
    # The page after the redirect: it shows the message and a refused value once.
    return admin.post("/settings/database", data={**base, **fields}).text


page = admin.get("/settings?section=database").text
check('name="pg_pool_max"' in page and 'min="1"' in page and 'max="100"' in page,
      "the field sits by the pool switch, 1-100")
if not ON_PG:
    check("Connections:" not in page and "No pool" not in page, "SQLite: no state line")
    send(pg_pool_max="abc")
    check(db.database_config(reload=True).pool_max == 8 and "Enter a whole number" not in admin.get("/settings?section=database").text,
          "SQLite: the PostgreSQL field is not read, nothing refused, nothing changed")
else:
    db._db_config = dataclasses.replace(running, use_pool=True)
    db.close_pool()
    with db.connect() as conn:
        conn.execute("SELECT 1")
    page = admin.get("/settings?section=database").text
    check(re.search(r"Connections: \d+ in use, \d+ open, at most 8", page) is not None, "the state of the pool",
          f"({re.findall(r'Connections:[^<]*', page)})")
    LOGGED.clear()
    page = send(pg_pool_max="12")
    check(saved_file().get("pool_max") == 12 and db.database_config().pool_max == 12,
          "12 saved, and the running pool takes it at once (only the pool changed)", f"({saved_file()})")
    check(any("pool_max" in line and "8 -> 12" in line for line in LOGGED), f"the change is in the log ({LOGGED[-3:]})")
    check("Database settings saved." in page and "after a restart" not in page, "...it says it holds now")
    page = send(pg_pool_max="0")
    check(saved_file().get("pool_max") == 12, "0 is refused, nothing saved")
    check("Enter a whole number from 1 to 100." in page and re.search(r'name="pg_pool_max"[^>]*value="0"', page)
          and 'aria-invalid="true"' in page, "...by the field, with the value typed")
    send(pg_pool_max="")
    check(saved_file().get("pool_max") == 8, "an empty field is the default 8")
    page = send(pg_use_pool="")
    check(db.database_config().use_pool is False and "No pool: a new connection for every use" in page,
          "the pool switched off: the state says so")
    db._db_config = dataclasses.replace(running, use_pool=False)
    db.close_pool()
logging.getLogger("jellyscope").removeHandler(catcher)


print("--- the code review's findings (6. 12. 2026) ---")
logging.getLogger("jellyscope").addHandler(catcher)
from fastapi import Depends  # noqa: E402

from jellyscope import api, web_sessions  # noqa: E402
from jellyscope.web import busy_pool  # noqa: E402

# A full pool or an unreachable database: the pool says which (psycopg_pool raises the same PoolTimeout for both).
if PoolTimeout is not None:
    real_full = db.pool_is_full
    db.pool_is_full = lambda: False
    try:
        down = client.get("/test-busy-page", headers={"Accept-Language": "cs"})
        down_api = client.get("/api/test-busy")
    finally:
        db.pool_is_full = real_full
    check(down.status_code == 503 and "Jellyscope cannot reach its database right now." in down.text
          and "every connection to the database is taken" not in down.text,
          "a pool that is not full yet times out: the database is unreachable, not busy", f"({down.text[:200]})")
    check(down_api.status_code == 503 and down_api.json() == {"error": "database_unavailable"},
          "...and the API says so", f"({down_api.text[:120]})")

    # The API's log does not wait another 10 s to record a busy answer.
    RECORDED: list[int] = []
    real_record = api.record_use
    api.record_use = lambda key, path, ip, status: RECORDED.append(status)

    def _busy_with_key(token: dict = Depends(api.verify_token)):
        raise PoolTimeout("couldn't get a connection after 10.00 sec")

    web.app.add_api_route("/api/test-busy-key", _busy_with_key)
    key = api.create_token("busy-key")["token"]
    try:
        answer = client.get("/api/test-busy-key", headers={"Authorization": f"Bearer {key}"})
    finally:
        api.record_use = real_record
    check(answer.status_code == 503 and RECORDED == [], f"a busy API answer is not written to the API log ({RECORDED})")

    # One warning a minute, the address without control characters.
    LOGGED.clear()
    busy_pool._last_warning = {}
    client.get("/test-busy-any/x%0Afake%20line")
    client.get("/test-busy-page")
    warnings = [line for line in LOGGED if "no free connection" in line or "cannot reach" in line]
    check(len(warnings) == 1 and "\n" not in warnings[0], f"one warning, no forged line ({warnings})")

    # A best-effort write of a session (its last use) does not swallow a full pool: the request would wait twice.
    real_connect, real_dialect = db.connect, db.current_dialect

    def _no_connection(*args, **kwargs):
        raise PoolTimeout("couldn't get a connection after 10.00 sec")

    db.connect, db.current_dialect = _no_connection, (lambda: dialect.POSTGRES)
    try:
        web_sessions._write("UPDATE web_sessions SET last_used_at = ? WHERE token_hash = ?", ("x", "y"),
                            best_effort=True, in_request=True)
        swallowed = True
    except PoolTimeout:
        swallowed = False
    try:
        cleaned = web_sessions.clean_up()          # maintenance (the quick sync, the start): skipped, not failed
    except PoolTimeout:
        cleaned = None
    finally:
        db.connect, db.current_dialect = real_connect, real_dialect
    check(not swallowed, "a session's side write in a request lets a full pool through")
    check(cleaned == 0, "the sessions' clean-up outside a request skips a full pool (the quick sync goes on)")

print("--- the ceiling field: odd input is refused, never a 500 ---")
from jellyscope.web.settings import connection  # noqa: E402

for raw in ("²", "①", "١٢", "9" * 5000, "+5", "1e2", "12.0", " -1 "):
    check(connection._read_pool_max(raw)[1] == connection.POOL_MAX_PROBLEM, f"{raw[:12]!r} is refused")
for raw, number in (("08", 8), (" 12 ", 12), ("", 8), ("100", 100)):
    check(connection._read_pool_max(raw) == (number, ""), f"{raw!r} reads as {number}")

print("--- a database.json with nonsense does not stop the start ---")
home = Path(os.environ["JELLYSCOPE_HOME"])
config_file = home / "data" / "database.json"
kept = config_file.read_text(encoding="utf-8") if config_file.exists() else None
config_file.parent.mkdir(parents=True, exist_ok=True)
# A nonsense ceiling is the default 8 (the file is still right); a nonsense port stops the start with the reason
# - the outage page, not a crash and not a fresh SQLite database (audit 14 Dec 2026, A3-05).
config_file.write_text('{"kind": "postgres", "pool_max": Infinity}', encoding="utf-8")
try:
    loaded = dialect.load_config(home, "data/x.db")
    check(loaded.pool_max == dialect.POOL_MAX_DEFAULT, f"pool_max Infinity: read, the default ceiling ({loaded.pool_max})")
except Exception as error:  # noqa: BLE001
    check(False, "pool_max Infinity: read, the default ceiling", f"({error!r})")
config_file.write_text('{"kind": "postgres", "port": Infinity}', encoding="utf-8")
try:
    dialect.load_config(home, "data/x.db")
    check(False, "port Infinity: the start stops with the reason")
except dialect.UnreadableConfig as error:
    check("database.json" in str(error), f"port Infinity: the start stops with the reason ({error})")
# The outage page used to advise deleting the file: on a PostgreSQL installation that is a new, empty SQLite
# database with /setup open to the first visitor - the very hazard A3-05 closed (the final review of 14 Dec 2026).
try:
    db.database_config(reload=True)
    advice = ""
except db.DatabaseUnavailable as error:
    advice = str(error)
check("Fix data/database.json" in advice and "or delete it" not in advice and "Do not delete it" in advice,
      f"the outage page says to fix the file and not to delete it ({advice[:160]})")
if kept is None:
    config_file.unlink()
else:
    config_file.write_text(kept, encoding="utf-8")


print("--- the pool changed while running (PostgreSQL) ---")
if ON_PG:
    import threading  # noqa: E402

    from psycopg_pool import PoolClosed  # noqa: E402

    db._db_config = dataclasses.replace(running, use_pool=True, pool_max=8)
    db.close_pool()
    with db.connect() as conn:
        conn.execute("SELECT 1")
    shared = db._pool
    stale = dataclasses.replace(db.database_config(), pool_max=5)
    check(db._get_pool(stale) is None and db._pool is shared and not shared.closed,
          "a configuration that is not the running one does not touch the shared pool (it connects directly)")
    shared.close()
    try:
        with db.connect() as conn:
            conn.execute("SELECT 1")
        recovered = True
    except PoolClosed:
        recovered = False
    check(recovered and db._pool is not shared and not db._pool.closed, "a pool closed under a request: it takes the new one")
    db._db_config = dataclasses.replace(db.database_config(), pool_max=6)
    errors: list[str] = []

    def use() -> None:
        try:
            with db.connect() as conn:
                conn.execute("SELECT 1")
        except Exception as error:  # noqa: BLE001
            errors.append(repr(error))

    threads = [threading.Thread(target=use) for _ in range(12)]
    [t.start() for t in threads]
    [t.join(30) for t in threads]
    check(not errors and db._pool.max_size == 6, f"twelve requests right after a change: one new pool, no error ({errors[:2]})")

    print("--- an unreachable database is not called busy ---")
    db._db_config = dataclasses.replace(running, use_pool=True, pool_max=2, port=1)
    db.close_pool()
    import time  # noqa: E402

    started = time.monotonic()
    down = client.get("/test-busy-db")
    check(down.status_code == 503 and "cannot reach its database" in down.text and time.monotonic() - started < 15,
          f"PostgreSQL unreachable: 503 'cannot reach', not 'busy' ({down.status_code} {down.text[:120]})")
    db._db_config = dataclasses.replace(running, use_pool=True)
    db.close_pool()

    print("--- the form keeps what is saved ---")
    db._db_config = dataclasses.replace(running, use_pool=True)
    db.close_pool()
    send(pg_pool_max="12")
    LOGGED.clear()
    send(pg_pool_max="14")
    check(any("pool_max: 12 -> 14" in line and "boss" in line for line in LOGGED), f"the log says who ({LOGGED[-2:]})")
    # Saved 20 while 14 runs (as when a restart is pending): a refused value keeps the saved 20, not the running 14.
    saved = json.loads((Path(os.environ["JELLYSCOPE_HOME"]) / "data" / "database.json").read_text(encoding="utf-8"))
    (Path(os.environ["JELLYSCOPE_HOME"]) / "data" / "database.json").write_text(json.dumps({**saved, "pool_max": 20}),
                                                                               encoding="utf-8")
    refused = send(pg_pool_max="0")
    check(refused.count("Enter a whole number from 1 to 100.") == 1, "the refusal is said once, by the field")
    check(re.search(r'aria-describedby="pg_pool_max_problem pg_pool_max_hint"', refused) is not None,
          "...the field names its problem and its hint")
    again = admin.get("/settings?section=database").text
    check(re.search(r'name="pg_pool_max"[^>]*value="20"', again) is not None, "the next visit shows the saved 20")
    check(re.search(r'aria-describedby="pg_pool_max_hint"', again) is not None, "the hint belongs to the field")

    # The page sent back unchanged changes nothing.
    page = admin.get("/settings?section=database").text
    before = (Path(os.environ["JELLYSCOPE_HOME"]) / "data" / "database.json").read_text(encoding="utf-8")
    send(pg_pool_max=re.search(r'name="pg_pool_max"[^>]*value="(\d+)"', page).group(1))
    after = (Path(os.environ["JELLYSCOPE_HOME"]) / "data" / "database.json").read_text(encoding="utf-8")
    check(json.loads(after) == json.loads(before), "the form sent back unchanged changes nothing")
    db._db_config = dataclasses.replace(running, use_pool=False)
    db.close_pool()


print("--- the second review (6. 12. 2026) ---")
check(db.is_pool_timeout(PoolTimeout("x")) if PoolTimeout else True, "is_pool_timeout knows the pool's timeout")
check(not db.is_pool_timeout(RuntimeError("x")), "...and nothing else")


class FakePool:
    """A pool's counters as psycopg_pool reports them (get_stats), set by the test."""
    closed = False

    def __init__(self, max_size: int) -> None:
        self.max_size, self.stats = max_size, {}

    def get_stats(self) -> dict:
        return dict(self.stats)


real_pool = db._pool
fake = FakePool(4)
db._pool = fake
try:
    fake.stats = {"pool_size": 4, "pool_available": 0, "connections_num": 4, "connections_errors": 4}
    check(db.pool_is_full() is False, "a pool that never connected (its attempts under way count as open): unreachable")
    db._last_check.clear()
    fake.stats = {"pool_size": 4, "pool_available": 0, "connections_num": 4, "connections_errors": 0}
    check(db.pool_is_full() is True, "every connection open and lent out: full")
    fake.stats = {"pool_size": 2, "pool_available": 0, "connections_num": 9, "connections_errors": 7}
    check(db.pool_is_full() is False, "fewer open than the ceiling at a timeout: the database is unreachable")
    fake.stats = {"pool_size": 4, "pool_available": 0, "connections_num": 9, "connections_errors": 7}
    check(db.pool_is_full() is False, "...and stays so while no connection succeeds (backoff: no new errors either)")
    fake.stats = {"pool_size": 4, "pool_available": 0, "connections_num": 11, "connections_errors": 7}
    check(db.pool_is_full() is True, "connections succeed again: a timeout now means full")
    db._pool, fake2 = FakePool(4), None
    db._pool.stats = {"pool_size": 4, "pool_available": 0, "connections_num": 30, "connections_errors": 20}
    check(db.pool_is_full() is True, "a new pool's first check after an outage it recovered from: full, not unreachable")
finally:
    db._pool = real_pool

if PoolTimeout is not None:
    busy_pool._last_warning = {}
    LOGGED.clear()
    real_full = db.pool_is_full
    try:
        db.pool_is_full = lambda: True
        client.get("/test-busy-page")
        client.get("/test-busy-page")
        db.pool_is_full = lambda: False
        client.get("/test-busy-page")
    finally:
        db.pool_is_full = real_full
    kinds = [line for line in LOGGED if "no free connection" in line or "cannot be reached" in line]
    check(len(kinds) == 2 and "cannot be reached" in kinds[1], f"each kind has its own minute ({kinds})")
    busy_pool._last_warning = {"busy": 0.0}
    busy_pool._suppressed = {"busy": 3}
    LOGGED.clear()
    db.pool_is_full = lambda: True
    try:
        client.get("/test-busy-page")
    finally:
        db.pool_is_full = real_full
    check(any("3 more not logged" in line for line in LOGGED), f"the next warning counts the ones left out ({LOGGED[-1:]})")


if PoolTimeout is not None:
    from contextlib import ExitStack  # noqa: E402

    from psycopg_pool import ConnectionPool  # noqa: E402

    never_opened = ConnectionPool(conninfo="", open=False)     # raises PoolClosed like a pool closed under a request
    with ExitStack() as stack:
        borrowed = db._borrow(stack, never_opened)
    check(borrowed is None, "a pool closed and none in its place (switched off): no error, connect goes directly")

logging.getLogger("jellyscope").removeHandler(catcher)
print()
print(f"DONE - failures: {failures}")
sys.exit(1 if failures else 0)
