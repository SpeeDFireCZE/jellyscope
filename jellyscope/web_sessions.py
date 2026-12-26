"""Sign-in sessions kept on the server: signing out ends every copy of the cookie.

The session cookie is Starlette's - signed, so nobody forges one, but a copy anybody who saw it may keep (a
shared computer, a plain-http network, a backup of the browser's profile). The server used to keep no list of
sessions, so a copy made before signing out went on opening the account, and an account from Jellyfin, whose
fingerprint never changes, had no way to end it short of being deleted.

Now the cookie carries a random token and the table `web_sessions` a record of it - only its hash, so whoever
reads the database (or a backup) signs in with nothing. web.base.current_account accepts a session only while
its record exists and the fingerprint still fits (both must hold); signing out deletes the record, and so do
the checks that end a session (a changed password, an account disabled in Jellyfin, Jellyfin sign-in switched
off for viewers). A deleted account takes its records with it (ON DELETE CASCADE).

A record lives LIFETIME_SECONDS since it was last used, as the cookie does, and at the longest the administrator's
number of days since the person signed in (limit_setting): a stolen session somebody keeps using ends too. An account
the administrator left out of that (accounts.keep_signed_in: a service account, a screen on a wall) has the first rule
only. What begins the days again is proving who one is - a sign-in, a changed password. Every request looks the record up
once by the primary key and writes nothing - the time of the last use moves at most every TOUCH_SECONDS:
SQLite has a single writer, and an image or a style is a request too. Expired records are cleaned at start and
by the quick refresh (tasks._run_recent); one that nobody cleaned yet is refused all the same.

Those writes on the side (the touch, ending a session a check refused, the clean-up) run on the event loop and
may be skipped, so they wait for another writer (a VACUUM, a restore, a long import) only briefly and give up
quietly: the next request or refresh tries again, and a check that refused a session refuses its copies again.
Signing out does wait - it must not be skipped.
"""
from __future__ import annotations

import hashlib
import re
import secrets
import sqlite3
from datetime import UTC, datetime, timedelta
from typing import Any

from . import db, dialect

# The key of the token in the session cookie.
COOKIE_KEY = "session_token"
# The cookie's life (web/__init__.py gives it to SessionMiddleware) and the record's: unused this long, over.
LIFETIME_SECONDS = 14 * 24 * 3600
# The time of the last use moves at most this often.
TOUCH_SECONDS = 300
# The limit since the sign-in (Settings → Accounts): on, and after how many days.
LIMIT_ENABLED = "session_limit_enabled"
LIMIT_DAYS = "session_limit_days"
LIMIT_DEFAULT, LIMIT_MIN, LIMIT_MAX = 30, 1, 365
# How long a write on the side waits for another writer's lock before it is skipped.
SIDE_WRITE_WAIT_MS = 200


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _cutoff(seconds: int) -> str:
    return (datetime.now(UTC) - timedelta(seconds=seconds)).strftime(db.TIME_FORMAT)


def _lock_errors() -> tuple[type[Exception], ...]:
    """What the database answers when its lock could not be had in time: an operational error of its driver."""
    if db.current_dialect() == dialect.POSTGRES:
        import psycopg

        return (sqlite3.OperationalError, psycopg.OperationalError)
    return (sqlite3.OperationalError,)


def _write(sql: str, params: Any, best_effort: bool = False, in_request: bool = False) -> int:
    """One write. Returns how many rows it changed.

    best_effort: a write on the side (see the module's docstring) - it waits for the lock SIDE_WRITE_WAIT_MS at
    most and is skipped (0) when it cannot have it. in_request: a side write of a request lets a full pool through
    - skipped, the request went on to its next query and waited another 10 s before its 503; outside a request (the
    clean-up of the quick sync, the start) a full pool is skipped like a lock, the task goes on.
    """
    try:
        with db.connect() as conn:
            if best_effort:
                conn.execute(dialect.short_lock_wait(conn.kind, SIDE_WRITE_WAIT_MS))
            cursor = conn.execute(sql, params)
    except _lock_errors() as error:
        if not best_effort or (in_request and db.is_pool_timeout(error)):
            raise
        return 0
    return int(cursor.rowcount or 0)


def side_write(sql: str, params: Any) -> bool:
    """A write on the side of a request that may be skipped (the module's docstring): it waits for another writer's
    lock SIDE_WRITE_WAIT_MS at most and gives up quietly. True when it changed a row."""
    return _write(sql, params, best_effort=True, in_request=True) > 0


def limit_setting() -> tuple[bool, int]:
    """The limit since the sign-in as saved: (on, how many days). Both of one moment: "on" from before a save with the
    number from after it would end a sign-in for good."""
    enabled, days = db.get_settings_together(LIMIT_ENABLED, LIMIT_DAYS)
    return enabled != "0", max(LIMIT_MIN, min(LIMIT_MAX, int(days))) if days.isdecimal() else LIMIT_DEFAULT


def limit_days(account: dict[str, Any] | None = None) -> int:
    """After how many days since signing in everybody signs in again, however often they come; 0 = never - for an
    `account` the administrator left out too."""
    enabled, days = limit_setting()
    # .get: a restored backup of 1.10.2 has no such column until the restart, and somebody may be signing in already.
    return days if enabled and not (account or {}).get("keep_signed_in") else 0


def create(account_id: int) -> str:
    """A record of a new sign-in. Returns the token for the cookie - the only place it is kept."""
    token = secrets.token_urlsafe(32)
    now = db.utcnow()
    with db.connect() as conn:
        conn.execute("INSERT INTO web_sessions (token_hash, account_id, created_at, last_used_at) VALUES (?, ?, ?, ?)",
                     (_hash(token), account_id, now, now))
    return token


def keep_only(token: Any, account_id: int) -> tuple[str, int] | None:
    """Ends every other session of the account. This one goes on under a new token - its own record, so its days since the
    sign-in go on too. Returns (the new token, how many others ended).

    One transaction, and None when this session has ended meanwhile: another request of it was faster, or somebody ended it.
    A new record written then would begin the days again without anybody proving who they are - two requests at once
    gave a stolen session as many days as it wanted (the review of 25 Dec 2026).
    """
    if not isinstance(token, str) or not token:
        return None
    fresh = secrets.token_urlsafe(32)
    with db.connect() as conn:
        if not conn.execute("UPDATE web_sessions SET token_hash = ? WHERE token_hash = ? AND account_id = ?",
                            (_hash(fresh), _hash(token), account_id)).rowcount:
            return None
        others = conn.execute("DELETE FROM web_sessions WHERE account_id = ? AND token_hash <> ?", (account_id, _hash(fresh)))
    return fresh, int(others.rowcount or 0)


def lasts_until(token: Any, account: dict[str, Any]) -> str:
    """The moment the limit ends this session of the account (UTC, db.TIME_FORMAT). "" = there is no limit for it, or no
    such session."""
    days = limit_days(account)
    if not days or not isinstance(token, str) or not token:
        return ""
    since = db.query_value("SELECT created_at FROM web_sessions WHERE token_hash = ?", (_hash(token),))
    return (datetime.strptime(str(since), db.TIME_FORMAT) + timedelta(days=days)).strftime(db.TIME_FORMAT) if since else ""


def account_of(token: Any) -> dict[str, Any] | None:
    """The account whose live record the token is - one lookup by the primary key. None = no such session.

    The account's row comes in the same query, so a request asks the database once. An expired record is
    deleted here, unused for too long or over the limit since the sign-in; a used one is touched only when
    TOUCH_SECONDS passed since the last time.
    """
    if not isinstance(token, str) or not token:
        return None
    token_hash = _hash(token)
    row = db.query_one("SELECT s.created_at AS session_created_at, s.last_used_at AS session_last_used_at, a.* FROM web_sessions s"
                       " JOIN accounts a ON a.id = s.account_id WHERE s.token_hash = ?", (token_hash,))
    if row is None:
        return None
    signed_in, last_used = str(row.pop("session_created_at") or ""), str(row.pop("session_last_used_at") or "")
    days = limit_days(row)
    if last_used < _cutoff(LIFETIME_SECONDS) or (days and signed_in < _cutoff(days * 86400)):
        end(token, best_effort=True, in_request=True)
        return None
    if last_used < _cutoff(TOUCH_SECONDS):
        _write("UPDATE web_sessions SET last_used_at = ? WHERE token_hash = ?", (db.utcnow(), token_hash),
               best_effort=True, in_request=True)
    return row


def end(token: Any, best_effort: bool = False, in_request: bool = False) -> None:
    """Ends one session: every copy of its cookie stops opening the account.

    best_effort for a session a check refused (web.base.current_account), never for signing out.
    """
    if isinstance(token, str) and token:
        _write("DELETE FROM web_sessions WHERE token_hash = ?", (_hash(token),), best_effort, in_request)


def end_all(account_id: int, best_effort: bool = False) -> int:
    """Ends every session of the account. Returns how many there were (0 when a best-effort one was skipped)."""
    return _write("DELETE FROM web_sessions WHERE account_id = ?", (account_id,), best_effort)


# A statement of the sessions' table or its index in a schema file (reset): CREATE ... web_sessions ... ;
_SCHEMA_STATEMENT = re.compile(r"^CREATE [^;(]*\bweb_sessions\b[^;]*;", re.M)


def _schema_statements(kind: str) -> list[str]:
    """The table and its index as the dialect's schema file makes them - one source with init_db."""
    schema = db.SCHEMA_POSTGRES if kind == dialect.POSTGRES else db.SCHEMA_SQLITE
    return _SCHEMA_STATEMENT.findall(schema.read_text(encoding="utf-8"))


def reset() -> None:
    """After a restored backup everybody signs in again.

    The backup's records must not come back - a copy of a cookie signed out since the backup was made would open
    the account again - and a backup from before the sessions has no table for them: every request with a cookie
    and every sign-in would fail until the restart. So the table is made when it is missing, and emptied.
    """
    with db.connect() as conn:
        for statement in _schema_statements(conn.kind):
            conn.execute(statement)
        conn.execute("DELETE FROM web_sessions")


def clean_up(at_most: int | None = None) -> int:
    """Deletes the records unused for longer than their life and those over the limit since the sign-in - on the side,
    skipped under a lock. Returns how many. Called as soon as the limit is saved too: what a lower number ended must not
    open again when the number is raised.
    `at_most` = no more than that many stay, the ones used last (a public demo, where anybody signs in)."""
    days = limit_days()
    ended = _write("DELETE FROM web_sessions WHERE last_used_at < ?"
                   " OR (created_at < ? AND account_id IN (SELECT id FROM accounts WHERE keep_signed_in IS NULL))",
                   (_cutoff(LIFETIME_SECONDS), _cutoff(days * 86400) if days else ""), best_effort=True)
    if at_most is not None:
        ended += _write("DELETE FROM web_sessions WHERE token_hash NOT IN"
                        " (SELECT token_hash FROM web_sessions ORDER BY last_used_at DESC, created_at DESC LIMIT ?)", (at_most,), best_effort=True)
    return ended
