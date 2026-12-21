#!/bin/bash
#
# Updating Jellyscope from git.
#
# Usage:
#     /opt/jellyscope/deploy/update.sh
#
# Run it as the account that owns the installation - not as root.
#
# What it does:
#     1. backs the database up
#     2. pulls the new version (git pull)
#     3. installs any new dependencies
#     4. restarts and checks that the app came up
#
# Your data and settings are untouched - `data/` and `.env` are not in git.

set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VENV="$APP_DIR/.venv"
APP_USER="$(id -un)"
OWNER="$(stat -c '%U' "$APP_DIR/run.py")"

say()  { printf '\n\033[1m▸ %s\033[0m\n' "$*"; }
ok()   { printf '  ✓ %s\n' "$*"; }
warn() { printf '  ! %s\n' "$*"; }
die()  { printf '\n\033[31m✗ %s\033[0m\n\n' "$*" >&2; exit 1; }

[[ -d "$APP_DIR/.git" ]] || die "$APP_DIR is not a git repository - update it by hand."

# No updating as root. Besides security there is a practical reason:
# root would leave files in the repository and the virtual environment
# that the app, running under its own account, could no longer touch.
if [[ $EUID -eq 0 && "${ALLOW_ROOT:-}" != "1" ]]; then
    die "Do not run the update as root - it would leave behind files the
     app cannot touch under its own account.

     Run it as the owner of the installation:
         sudo -u $OWNER $0"
fi

# The update runs as whoever owns the installation - **not as root**.
#
# Since version 2.35.2 git refuses to work in a repository owned by
# somebody else than the person running it - it reports a dubious
# ownership error. This script used to run as root and work around that
# with `sudo -u`, which was a source of trouble. Now it is simple: run
# it as the owner of the app and there is nothing to complain about.
if [[ "$APP_USER" != "$OWNER" ]]; then
    die "This installation belongs to '$OWNER', but you are running it as '$APP_USER'.

     Run the update as the owner:
         sudo -u $OWNER $0

     (If you installed Jellyscope under your own account, just run the
     script without sudo:  $0)"
fi

git_() { git -C "$APP_DIR" "$@"; }

# Check right at the start, so a problem shows up here and not in the
# middle of the work.
git_ rev-parse --git-dir >/dev/null 2>&1 || die "Git cannot work with $APP_DIR.

     Most common cause: the folder belongs to somebody else. Unify the
     ownership:
         sudo chown -R $APP_USER $APP_DIR

     If that does not help, allow git to use this repository:
         git config --global --add safe.directory $APP_DIR"

say "Jellyscope - update"
echo "  folder: $APP_DIR"
echo "  user:   $APP_USER"

# One update at a time, also against the app's Update button: both take
# data/update.lock (the final review of 14 Dec 2026). Run again by its own
# new version (the end of step 2), the script reopens the file and takes the
# lock anew. flock comes with util-linux; without it there is no lock.
mkdir -p "$APP_DIR/data"
if command -v flock >/dev/null; then
    exec 9>>"$APP_DIR/data/update.lock"
    flock -n 9 || die "An update is running already (the app's Update button
     or another update.sh). Try again once it is done."
fi

# The app's own Python reads data/database.json and makes the SQLite backup.
# Broken (the system Python upgraded or removed under it), the update stopped
# on a bare "No such file" - and a PostgreSQL installation was even taken for
# SQLite, with no backup (the final review of 14 Dec 2026).
"$VENV/bin/python" -c 'import json, sqlite3' >/dev/null 2>&1 || die "The app's Python environment ($VENV) does not run.

     Nothing has been changed. Let install.sh rebuild it - it notices a
     broken .venv and builds a new one. Your database and .env stay where
     they are:

         bash deploy/install.sh

     and run this update again."

# --- 1. backup -------------------------------------------------------------

# Set for both branches below: the way back at the end names this folder
# even when the backup was made by the previous version of this script.
BACKUP_DIR="$APP_DIR/data/before-update"

# Started again by its own previous version (see the end of step 2)? The
# backup is from a moment ago - a second one would only take space.
if [[ "${JELLYSCOPE_UPDATE_ZNOVU:-}" == "1" ]]; then
say "Database backup"
ok "done a moment ago by the previous version of this script"
else
say "Database backup"
# We back up before changing anything. If the update goes wrong, there is
# somewhere to go back to - and it costs a few seconds.
mkdir -p "$BACKUP_DIR"
STAMP="$(date +%Y%m%d-%H%M%S)"

# Which database the app uses is in data/database.json. We read it with
# the same python the app runs on, so nobody has to decipher it with
# sed. The path is relative to the current directory, hence the `cd`
# just below. (When python reads a script from stdin, sys.argv[0] is
# only "-", not a path - deriving the folder from it would not work.)
db_field() {
    "$VENV/bin/python" - "$1" <<'PY' 2>/dev/null || true
import json, pathlib, sys
try:
    data = json.loads(pathlib.Path("data/database.json").read_text(encoding="utf-8"))
    print(data.get(sys.argv[1], ""))
except Exception:
    print("")
PY
}

# One key of .env the way the app reads it (config._load_dotenv): the first
# "key=value" line, quotes around the value dropped.
env_field() {
    "$VENV/bin/python" - "$1" <<'PY' 2>/dev/null || true
import pathlib, sys
try:
    for line in pathlib.Path(".env").read_text(encoding="utf-8").splitlines():
        key, sep, value = line.strip().partition("=")
        if sep and not key.startswith("#") and key.strip() == sys.argv[1]:
            print(value.strip().strip('"').strip("'"))
            break
except Exception:
    pass
PY
}

cd "$APP_DIR"
DB_KIND="$(db_field kind)"
[[ -n "$DB_KIND" ]] || DB_KIND="sqlite"   # no file = the default SQLite

case "$DB_KIND" in

    postgres)
        if ! command -v pg_dump >/dev/null; then
            warn "The database is PostgreSQL, but pg_dump is not installed."
            warn "Install it:  sudo apt install postgresql-client"
            warn "Or update without a backup:  SKIP_BACKUP=1 $0"
            [[ "${SKIP_BACKUP:-}" == "1" ]] \
                || die "I will not update without a backup."
            warn "SKIP_BACKUP=1 - continuing without a backup"
        else
            DUMP="$BACKUP_DIR/jellyscope-$STAMP.sql"
            # The password goes in through an environment variable, not
            # the command line - process arguments are visible to
            # everyone on the machine.
            PGPASSWORD="$(db_field password)" \
            pg_dump -h "$(db_field host)" \
                    -p "$(db_field port)" \
                    -U "$(db_field user)" \
                    -d "$(db_field database)" \
                    --no-password > "$DUMP"
            ok "PostgreSQL backed up to $(basename "$DUMP") ($(du -h "$DUMP" | cut -f1))"
        fi
        ;;

    *)
        # Every SQLite database the app can be using: the path in
        # data/database.json, DATABASE_PATH from the environment or .env
        # (relative to the app's folder unless absolute) and whatever lies in
        # data/. Only data/*.db used to be backed up - a database elsewhere got
        # "no database to back up" and the update went on without a backup
        # (audit 14 Dec 2026).
        shopt -s nullglob
        DB_CANDIDATES=("$APP_DIR"/data/*.db)
        shopt -u nullglob
        DB_CANDIDATES+=("$(db_field path)" "${DATABASE_PATH:-}" "$(env_field DATABASE_PATH)")
        declare -A DB_SEEN=()
        DB_FILES=()
        for db in "${DB_CANDIDATES[@]}"; do
            [[ -n "$db" ]] || continue
            [[ "$db" == /* ]] || db="$APP_DIR/$db"
            [[ -f "$db" ]] || continue
            db="$(realpath "$db")"
            [[ -z "${DB_SEEN[$db]:-}" ]] || continue
            DB_SEEN[$db]=1
            DB_FILES+=("$db")
        done

        if [[ ${#DB_FILES[@]} -eq 0 ]]; then
            ok "no database to back up (first run?)"
        else
            for db in "${DB_FILES[@]}"; do
                STEM="$BACKUP_DIR/$(basename "$db" .db)-$STAMP"
                DEST="$STEM.db"
                n=1
                while [[ -e "$DEST" ]]; do
                    DEST="$STEM-$n.db"
                    n=$((n + 1))
                done
                # The backup API of SQLite makes a consistent snapshot even
                # while the app writes. A plain copy of a WAL database misses
                # what still waits in the -wal file and can catch a checkpoint
                # half-way. The sqlite3 tool is not installed everywhere - the
                # app's own Python is. The copy is private like the database:
                # it holds the keys and the password hashes.
                "$VENV/bin/python" - "$db" "$DEST" <<'PY'
import os, sqlite3, sys
os.umask(0o077)
source, target = sqlite3.connect(sys.argv[1]), sqlite3.connect(sys.argv[2])
source.backup(target)
source.close()
target.close()
PY
            done
            ok "SQLite backed up to $BACKUP_DIR"
        fi
        ;;
esac

# We keep the last ten backups, otherwise the folder would grow forever.
# Only when there are more: in an empty folder `ls dir/*` fails, and with
# `set -e` and `pipefail` the whole update ended right here, silently -
# on the first run, or with PostgreSQL and SKIP_BACKUP=1.
shopt -s nullglob
BACKUPS=("$BACKUP_DIR"/*)
shopt -u nullglob
if [[ ${#BACKUPS[@]} -gt 10 ]]; then
    ls -1t "${BACKUPS[@]}" | tail -n +11 | xargs -r rm --
fi
fi

# --- 2. pulling the new version --------------------------------------------

say "Pulling the new version"

# Is the environment built on a new enough Python? The app needs 3.11 or
# newer since Starlette 1.8 (and 3.10 gets no security fixes after October
# 2026). The minimum lives in deploy/python-minimum - one place for this
# script, install.sh and the update button. Without this check pip would
# be the one to complain, with a message that never names the cause:
#
#     ERROR: Could not find a version that satisfies the requirement fastapi
#
# It reads as "the package does not exist", not as "your Python is too
# old" - and the update would stop there with no idea what to do next.
#
# It runs BEFORE the new version is pulled, with the minimum of the
# version that is coming: after the pull the running app would already
# get new templates over its old code, and nothing would be unchanged.
check_python() {
    MIN_PY="$1"
    [[ "$MIN_PY" =~ ^3\.[0-9]+$ ]] || MIN_PY="3.11"
    if "$VENV/bin/python" -c "import sys; sys.exit(0 if sys.version_info >= (3, ${MIN_PY#3.}) else 1)" 2>/dev/null; then
        return 0
    fi
    OLD="$("$VENV/bin/python" -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null || echo '?')"
    die "The virtual environment is built on Python $OLD, the new version needs $MIN_PY+.

     Nothing has been pulled or installed, the app keeps running on what it has.

     Add a newer Python NEXT TO the current one - do not upgrade the
     whole system over this and do not remove the old one, other things
     on the machine may depend on it:

         sudo apt install python$MIN_PY python$MIN_PY-venv

     Then let install.sh rebuild the environment - it notices an old
     .venv, throws it away and builds a new one. Your database and .env
     stay where they are:

         bash deploy/install.sh

     and run this update again."
}

if [[ "${JELLYSCOPE_UPDATE_ZNOVU:-}" == "1" ]]; then
    # The previous version of this script pulled a moment ago and checked
    # Python against what came. We do not pull again: the version we came
    # FROM would then be the one just pulled, and the way back below
    # (`git reset --hard $BEFORE`) would lead nowhere.
    BEFORE="${JELLYSCOPE_UPDATE_PRED:-}"
    [[ "$BEFORE" =~ ^[0-9a-f]{4,64}$ ]] || BEFORE="$(git_ rev-parse --short HEAD)"
    AFTER="$(git_ rev-parse --short HEAD)"
    ok "pulled by the previous version of this script: $BEFORE → $AFTER"
else
    BEFORE="$(git_ rev-parse --short HEAD)"

    if ! git_ diff --quiet HEAD; then
        # The files are listed: "local changes" alone sent the owner looking for edits nobody made (20. 12. 2026).
        warn "There are local changes in the folder:"
        git_ status --short --untracked-files=no 2>/dev/null | head -n 20 | sed 's/^/      /' || true
        warn "Show them in full with:"
        warn "  git -C $APP_DIR diff"
        die "Not updating, so you do not lose them."
    fi

    # Fetch first, look, then move. `git pull` would do all three at once,
    # with no chance to stop before the code changes.
    git_ fetch --quiet
    UPSTREAM="$(git_ rev-parse --verify --quiet '@{u}')" \
        || die "This branch does not follow any branch on the server, there is nothing to pull from.

     Show which branch you are on:
         git -C $APP_DIR status"
    MIN_NEW="$( { git_ show "$UPSTREAM:deploy/python-minimum" | tr -d '[:space:]'; } 2>/dev/null || true)"
    check_python "$MIN_NEW"

    git_ merge --ff-only "$UPSTREAM"
    AFTER="$(git_ rev-parse --short HEAD)"

    if [[ "$BEFORE" == "$AFTER" ]]; then
        ok "you already have the newest version ($AFTER)"
    else
        ok "$BEFORE → $AFTER"
        git_ log --oneline "$BEFORE..$AFTER" | sed 's/^/    /'
    fi

    # Did the update bring a new version of THIS script? The rest of the
    # run (dependencies, restart) belongs to the new version: the old one
    # cannot know what the new release needs - when 1.8.1 raised the
    # minimum to Python 3.11, the old script checked nothing and pip
    # failed with a message that never named the cause.
    if [[ "$BEFORE" != "$AFTER" ]] \
            && ! git_ diff --quiet "$BEFORE" "$AFTER" -- deploy/update.sh; then
        ok "the update script itself changed - continuing with the new version"
        exec env JELLYSCOPE_UPDATE_ZNOVU=1 JELLYSCOPE_UPDATE_PRED="$BEFORE" bash "$APP_DIR/deploy/update.sh"
    fi
fi

# --- 3. dependencies -------------------------------------------------------

say "Dependencies"

# The new script checks Python by its own rules too - against the
# minimum that is in the folder now.
check_python "$( { tr -d '[:space:]' < "$APP_DIR/deploy/python-minimum"; } 2>/dev/null || true)"

# `python -m pip`, not the .venv/bin/pip launcher - it may not exist and
# it carries a hard-coded path that breaks when the folder moves.
#
# pip itself first. A .venv keeps the pip it was created with for years,
# and pip has had its own security fixes (unpacking archives, following
# links). install.sh updates it; an update has to as well, or a server
# installed long ago never gets them. A failure here is not a reason to
# stop - the old pip still installs the requirements.
"$VENV/bin/python" -m pip install --quiet --upgrade pip \
    || warn "pip could not be updated - carrying on with the one there is"
"$VENV/bin/python" -m pip install --quiet -r "$APP_DIR/requirements.txt"

# The PostgreSQL driver is not in requirements.txt - a platform without its
# packages must not fail every update. Where install.sh (or a person) put it,
# it is brought to the version of requirements-postgres.txt here, or it
# would stay at the one of the day of the installation for good. A failure
# is a warning: the driver that is there keeps working.
if "$VENV/bin/python" -c "import psycopg" 2>/dev/null; then
    "$VENV/bin/python" -m pip install --quiet -r "$APP_DIR/requirements-postgres.txt" \
        || warn "The PostgreSQL driver could not be updated - the installed one keeps working."
fi
ok "up to date"

# --- 4. restart and check --------------------------------------------------

# Which process manager actually holds the service? We do not ask what is
# installed on the machine but who knows about Jellyscope - a server can
# have both systemd and supervisord, and restarting the wrong half would
# do nothing.
say "Restart"

# The update itself is done. The lock goes before the restart: nothing the
# service manager starts may inherit it.
exec 9>&-

# The user service comes first: it runs as us, so we can restart it
# without root. Only when there is none do we look at the system service
# and supervisord - those need sudo.
MANAGER=""
if command -v systemctl >/dev/null && systemctl --user cat jellyscope.service &>/dev/null; then
    MANAGER="systemd-user"
elif command -v systemctl >/dev/null && systemctl cat jellyscope.service &>/dev/null; then
    MANAGER="systemd"
elif command -v supervisorctl >/dev/null \
     && { [[ -f /etc/supervisor/conf.d/jellyscope.conf ]] \
          || sudo -n supervisorctl status jellyscope &>/dev/null; }; then
    # We check whether the config exists first - `sudo -n` always fails
    # when sudo wants a password, which is normal when running as an
    # ordinary user. Without this first condition the script would not
    # find supervisord, could not restart, and would leave the old
    # version running.
    MANAGER="supervisor"
fi

case "$MANAGER" in
    systemd-user)
        systemctl --user restart jellyscope
        sleep 5
        STATUS="$(systemctl --user is-active jellyscope || true)"
        echo "  systemd (user service): $STATUS"
        RUNNING=$([[ "$STATUS" == "active" ]] && echo 1 || echo 0)
        LOG_CMD="journalctl --user -u jellyscope -n 25 --no-pager"
        RESTART_CMD="systemctl --user restart jellyscope"
        ;;
    systemd)
        sudo systemctl restart jellyscope
        sleep 5
        STATUS="$(systemctl is-active jellyscope || true)"
        echo "  systemd: $STATUS"
        RUNNING=$([[ "$STATUS" == "active" ]] && echo 1 || echo 0)
        LOG_CMD="sudo journalctl -u jellyscope -n 25 --no-pager"
        RESTART_CMD="sudo systemctl restart jellyscope"
        ;;
    supervisor)
        sudo supervisorctl restart jellyscope >/dev/null
        sleep 5
        STATUS="$(sudo supervisorctl status jellyscope || true)"
        echo "  supervisord: $STATUS"
        RUNNING=$(grep -q RUNNING <<<"$STATUS" && echo 1 || echo 0)
        LOG_CMD="tail -n 25 $APP_DIR/data/logs/err.log"
        RESTART_CMD="sudo supervisorctl restart jellyscope"
        ;;
    *)
        warn "The jellyscope service is managed by neither systemd nor"
        warn "supervisord (or I cannot reach it without a password)."
        warn "The code is updated, but you have to restart it yourself."
        RUNNING=-1
        ;;
esac

# The way back when the new version does not work. 1.9.0 renames the database to
# English names at its first start; the previous version cannot run on a converted
# database, so the backup from before the update comes first, then the old code.
way_back() {
    echo
    warn "Last 25 lines of the log:"
    eval "$LOG_CMD" 2>/dev/null || true
    echo
    warn "Going back to the previous version:"
    warn "  If the log mentions the database's conversion to English names (a file"
    warn "  jellyscope-*-before-conversion.* in the backup folder), restore the backup"
    warn "  from before the update first: $BACKUP_DIR"
    warn "  (README, \"Updating to 1.9.0\"). Then the old code:"
    warn "  git -C $APP_DIR reset --hard $BEFORE"
    warn "  $RESTART_CMD"
    die "The update failed."
}

if [[ $RUNNING -eq 0 ]]; then
    echo
    warn "The app did not come up."
    way_back
fi

if [[ $RUNNING -eq 1 ]]; then
    PORT="$(grep -E '^PORT=' "$APP_DIR/.env" 2>/dev/null | cut -d= -f2 || echo 8097)"
    if command -v curl >/dev/null; then
        CODE="$(curl -sS -o /dev/null -w '%{http_code}' "http://127.0.0.1:${PORT:-8097}/setup" 2>/dev/null || true)"
        if [[ "$CODE" == "503" ]]; then
            # Every address answers 503 with the outage page: the database could not be
            # opened or prepared - in 1.9.0 also a conversion that stopped. The page says why.
            echo
            warn "The app runs, but shows the outage page: it could not prepare the database."
            warn "Open it in the browser for the reason."
            way_back
        elif [[ "$CODE" =~ ^[23] ]]; then
            ok "the app answers"
        fi
    fi
    printf '\n  Done. Missing database columns were added automatically at startup.\n\n'
    exit 0
fi

# The restart did not happen. This state is nastier than it looks and is
# worth spelling out:
#
# Templates are read from files on every request, but the Python code
# stays in the process's memory. After a `git pull` without a restart
# you get NEW templates over OLD code - and a page that asks for a
# variable the old code does not send dies with "Internal Server
# Error". It looks like a bug in the app when all it needs is a restart.
cat <<EOF

════════════════════════════════════════════════════════════
  NOTE: the code is updated, but the app RUNS THE OLD VERSION

  I did not find what manages it, so I did not restart it.
  Until you do, some pages may report "Internal Server Error" -
  new templates over old code.

  Restart it the way you run it:

      sudo systemctl restart jellyscope       # system service
      systemctl --user restart jellyscope     # user service
      sudo supervisorctl restart jellyscope   # supervisord
════════════════════════════════════════════════════════════

EOF
