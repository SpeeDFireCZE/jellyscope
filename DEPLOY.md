# Deploying Jellyscope on Linux

How to get the app onto a server and keep it running. What the app *does*
is in [README.md](README.md).

It needs Python 3.11+, about 200 MB of disk and a reachable Jellyfin. No
database server is required, because SQLite is the default. `ffmpeg` is
only used by the ffprobe data source, and the installer takes care of it.

Prefer containers? Jump to [Docker](#docker): one `.env`, one
`docker compose up -d`, with the image built from the source or the
ready-made one from [Docker Hub](https://hub.docker.com/r/speedfirecze/jellyscope).

---

## Install

```bash
sudo mkdir -p /opt/jellyscope
sudo chown "$USER" /opt/jellyscope
git clone https://github.com/SpeeDFireCZE/jellyscope.git /opt/jellyscope
cd /opt/jellyscope
bash deploy/install.sh
```

The rest of this document and the service templates assume
`/opt/jellyscope`. Another folder works, since the installer writes the
real paths into the `.ready` configs, but avoid `/home`. The systemd unit
ships with `ProtectHome=true`, and a service that cannot see its own
folder starts and dies with a puzzling `ModuleNotFoundError`.

What the script installs, and nothing else (in particular, never
`apt upgrade`):

| Package | When | If it fails |
|---|---|---|
| `python3`, `python3-venv` | only when missing | The script stops; without them there is nothing to run. |
| `ffmpeg` | only when `ffprobe` is missing | Just a warning, and the app then takes technical data from Jellyfin. Skip it up front with `SKIP_FFMPEG=1 bash deploy/install.sh`: it is a large package and only the ffprobe data source uses it. |
| `requirements.txt` | into `.venv`, always | The script stops. |
| `requirements-postgres.txt` (the `psycopg` driver) | into `.venv`, always | Just a warning. Some platforms (Alpine/musl) have no prebuilt package; SQLite works without it, PostgreSQL does not. |

It also creates `.venv`, writes `.env` with a generated `SECRET_KEY` and
prepares configs for systemd and supervisord.

It does **not** install a process manager or a web server. It detects
which of the two process managers you already have and prints the right
commands. A web server is only needed for HTTPS; see [Reverse
proxy](#reverse-proxy).

Then pick one process manager. The `.ready` files already carry the real
paths of wherever you installed it, so `/opt/jellyscope` below is only
what the plain templates assume:

```bash
# systemd, user service (no root)
mkdir -p ~/.config/systemd/user
cp deploy/jellyscope.user.service.ready ~/.config/systemd/user/jellyscope.service
systemctl --user daemon-reload && systemctl --user enable --now jellyscope
sudo loginctl enable-linger "$USER"      # survives logout and reboot

# systemd, system service
sudo cp deploy/jellyscope.service.ready /etc/systemd/system/jellyscope.service
sudo systemctl daemon-reload && sudo systemctl enable --now jellyscope

# supervisord
sudo cp deploy/jellyscope.conf.ready /etc/supervisor/conf.d/jellyscope.conf
sudo supervisorctl reread && sudo supervisorctl update
```

Open `http://<server>:8097`, create the administrator account, and fill in
the Jellyfin address and API key in **Settings → Jellyfin**.

---

## `.env`

The only file you edit by hand. Everything else is configured in the app.

| Key | Default | Meaning |
|---|---|---|
| `HOST` | `127.0.0.1` | `0.0.0.0` makes it reachable from the network. |
| `PORT` | `8097` | The port to listen on. |
| `SECRET_KEY` | *(empty)* | Signs login cookies. Empty means it is generated into `data/secret_key`. |
| `DATABASE_PATH` | `data/jellyscope.db` | SQLite file. Ignored once you switch to PostgreSQL. |
| `SECURE_COOKIES` | *(off)* | Set to `1` behind HTTPS. Without working HTTPS nobody can sign in. |
| `FORWARDED_ALLOW_IPS` | *(empty)* | The proxy address, e.g. `127.0.0.1`. |
| `JELLYFIN_URL`, `JELLYFIN_API_KEY` | | Only pre-fill the form on the first start; afterwards the values come from the database. |

Restart after every change (`systemctl --user restart jellyscope`, or the
**Restart** button in Settings).

---

## Updates

```bash
cd /opt/jellyscope
bash deploy/update.sh
```

It copies the database into `data/before-update/` (the last ten copies
stay), pulls the newest release, installs the dependencies from
`requirements.txt` and restarts the service. It installs no system
packages, and `.env` and `data/` are otherwise untouched. When the files
cannot be written or the packages installed, the old version comes back by
itself and keeps running.

Only released versions are taken, with the translations that came after
them - the same as the button in the app does. When the branch has code
that is not released yet, the script says so and leaves it there. To test
it before its release, take the branch as it is:

```bash
UNRELEASED=1 bash deploy/update.sh
```

A folder that is past the last release stays where it is until the next
one. On a branch without a single release (a fork, say) the script follows
the branch.

Run it as the account that owns the installation. A dedicated account
(`sudo -u jellyscope bash deploy/update.sh`) usually may not restart a
system service: the script then says so and the last step is yours,
`sudo systemctl restart jellyscope`.

**Going back.** When the new version does not work, put back the code and
its packages, by the number of the version you had, and restart:

```bash
git reset --hard 1.10.2
.venv/bin/python -m pip install -r requirements.txt
sudo systemctl restart jellyscope      # or the way you run it
```

An older version runs on a newer database (columns it does not know stay
unused), with one exception, 1.8.x below. The next update goes forward
again.

**Updating from 1.8.x to 1.9.0** renames the tables, columns and settings of
the database to English at the first start. A backup named
`…-before-conversion` is written first and kept for 30 days, and 1.8.x then
refuses the converted database - going back means restoring that backup. See
[Updating to 1.9.0](README.md#updating-to-190-english-names-in-the-database)
in the README.

The **Update and restart** button in the new-version dialog does the same
from the browser. Before it downloads anything it tries the new version's
packages in a dry run (`pip install --dry-run`). When they cannot be
installed here - for example because the new version needs a newer
Python - nothing is downloaded, the running version keeps running and the
message says which Python is needed and what to do. In Docker the button
is off: there the update is a new image (`docker compose pull && docker
compose up -d` with the image from Docker Hub, or `git pull && docker
compose up -d --build` when you build it yourself). It is off as well where
the app may not write into its own folder, such as under the system or user
service made from `deploy/jellyscope.service`, which may write only into
`data/`. The dialog then says to update with `deploy/update.sh`.

The button also stops before it downloads anything when the folder is not
as git left it, and the message names what is in the way: files that differ
from the running version (a file whose only change is its permissions is
marked `(chmod)`), own commits the new version does not contain, folders the
app may not write into, or files the new version brings that already lie in
the folder outside git. When git
itself fails, the message quotes it. An update that fails later (a full
disk) puts the files and the packages back. The app's log gets the same, with up
to 50 names. `deploy/update.sh` lists the changed files too and stops.

---

## Docker

Everything is configured in one place, the same `.env` the app uses
without Docker. `docker compose` reads that file itself, so changing the
port means changing one line and starting again.

```bash
git clone https://github.com/SpeeDFireCZE/jellyscope.git
cd jellyscope
cp .env.example .env

# SECRET_KEY is the only value the container refuses to start without.
# Rewrite the line, do not append a second one: compose takes the last
# SECRET_KEY in the file, the application the first.
sed -i "s|^SECRET_KEY=.*|SECRET_KEY=$(python3 -c 'import secrets; print(secrets.token_hex(32))')|" .env

docker compose up -d
```

Then open <http://localhost:8097> and create the first account.

**Or the ready-made image from Docker Hub**, without git and without a
build: [`speedfirecze/jellyscope`](https://hub.docker.com/r/speedfirecze/jellyscope),
built at every release. Only two files are needed, the compose file and
the `.env`:

```bash
mkdir jellyscope && cd jellyscope
curl -fsSL -o docker-compose.yml https://raw.githubusercontent.com/SpeeDFireCZE/jellyscope/main/docker-compose.hub.yml
curl -fsSL -o .env https://raw.githubusercontent.com/SpeeDFireCZE/jellyscope/main/.env.example
sed -i "s|^SECRET_KEY=.*|SECRET_KEY=$(openssl rand -hex 32)|" .env

docker compose up -d
```

It is the same service as above, so everything below holds for it too,
with three differences:

- The image is built for **linux/amd64** and **linux/arm64** (a Raspberry
  Pi 4 or 5 with a 64-bit system, an Apple Silicon Mac, ARM servers).
  32-bit ARM (armv7) builds it from the source as above.
- It always carries ffprobe, `pg_dump` and the PostgreSQL driver: `FFPROBE`,
  `PGDUMP` and `PSYCOPG` are switches of the build and do nothing here.
- `latest` follows the newest release. To stay on one version, write it in
  the compose file instead (`image: speedfirecze/jellyscope:1.9.4`).

**Where to change what**, all of it in `.env`:

| | |
|---|---|
| `PORT` | the port, inside the container and out. One value for both places. |
| `BIND` | which address on the host publishes it. `127.0.0.1` behind a reverse proxy (the default), `0.0.0.0` without one. |
| `DATA_DIR` | where the data folder lives on the host. Default `./data`. |
| `SECRET_KEY` | signs the login cookie. **Required**: an empty one would be a hole, so the container will not start without it. |
| `TZ` | the container's time zone, `Europe/Prague` unless you set it. With a wrong one the evening peak in the charts moves by hours. A zone chosen in *Settings → General* wins over it. |
| `FFPROBE` | `0` builds an image without ffmpeg. It is about 250 MB smaller, and the technical data is limited to what Jellyfin reports. |
| `PGDUMP` | `0` builds an image without `pg_dump`, about 30 MB smaller. It only affects PostgreSQL backups, which then use the app's own export. |
| `PSYCOPG` | `0` builds an image without the PostgreSQL driver, about 20 MB smaller. Only for SQLite: without it a database switched to PostgreSQL cannot be opened. |
| `SECURE_COOKIES`, `FORWARDED_ALLOW_IPS` | behind HTTPS; see [Reverse proxy](#reverse-proxy). In a container `FORWARDED_ALLOW_IPS` is not `127.0.0.1`: the proxy's connection comes from the Docker network, so put that in, e.g. `172.16.0.0/12`. |
| `JELLYSCOPE_DEMO` | `1` runs the container as a public demo: everything can be looked at, nothing can be saved. Off unless set. It does not replace the login on a normal installation. A demo fills its database with made-up data, so give it its own empty `DATA_DIR`: on a real installation's data it refuses to start. Switched off again, its database is put aside (`jellyscope-demo-….db`) and Jellyscope starts with an empty one. Its account `demo` / `demodemo` signs in only in the demo mode, and there with no brake on wrong passwords, so no visitor can lock it for the others. |

**Data.** Everything worth keeping (the database, the log, the image
cache, backups) is in the folder mounted at `/app/data`. `docker compose
down` does not touch it, and a backup is a copy of that folder. Since this
version the folder is readable only by the account that runs Jellyscope,
so make that copy as that account or with `sudo`.

**Who owns that folder.** The application runs as UID 10001, while the
folder on the host belongs to whoever created it. On a first `docker
compose up` that is Docker itself, as root, and the application could not
write a single byte into it. The container therefore starts as root and
drops the privileges before the application starts, so the application
itself never runs as root.

While it is still root, it corrects the owner of that folder, **but only
when the folder is empty**. That is exactly the folder Docker created a
moment earlier. There is nothing in it to overwrite, so a first start
needs nothing from you.

A folder that already has something in it is left alone, even when the
owner is wrong: those are your files, and the container has no business
changing them behind your back. The application starts anyway, and every
page says which folder it cannot write to and what to run:

```bash
sudo chown -R 10001:10001 ./data
docker compose restart
```

Setting your own `user:` in `docker-compose.yml` skips all of this. The
ownership is then yours to manage, and the same page appears if the
application cannot reach the folder.

**Only `data/`, never the project folder.** `sudo chown -R 10001:10001 .`
looks like the same command and breaks the next `git pull` and the next
`scp`. The files then belong to a user that does not exist on the host, so
your own account can no longer write them, and git refuses a repository it
sees as somebody else's (*detected dubious ownership*). Keep the two apart:

```bash
sudo chown -R $USER:$USER /opt/jellyscope        # the code is yours
sudo chown -R 10001:10001 /opt/jellyscope/data   # the data is the container's
```

`data/` is in `.gitignore`, so git never touches it and the split holds.

**Or hand the container your own account instead.** Add `user:` to
`docker-compose.yml` and the application runs as you, so `data/` can stay
yours and no `chown` is needed at all:

```yaml
services:
  jellyscope:
    user: "1000:1000"       # id -u : id -g
```

The container then changes no ownership at all, and a folder it cannot
write to is reported on the page as usual.

**Reading files with ffprobe.** The container has to see the media. Mount
the library **read-only** and map the paths in *Settings → Data
collection*, because the path Jellyfin reports is not the path inside the
container:

```yaml
    volumes:
      - ./data:/app/data
      - /srv/media:/media:ro     # :ro on purpose - Jellyscope never writes there
```

**Backups.** The app notices it is in a container and sets the backup
folder itself, to `/app/data/backups`. On the host that is
`./data/backups`, so a backup is a file you can pick up without going into
the container. It only fills the folder in when nothing is set; a path you
chose yourself is never overwritten.

The reason: anything outside a mounted folder is written *into* the
container and disappears with the next build, while the task keeps
reporting success for months. That is worse than no backup, because you
believe you have one. To keep backups somewhere else entirely, mount that
place as a second volume and point the setting at it.

The backup task itself is still off by default. Turn it on in *Settings →
Tasks and backups*.

PostgreSQL is dumped with `pg_dump`, which the image carries. `PGDUMP=0`
leaves it out and the app falls back to its own export, which works;
`pg_dump` is just better at it. SQLite backs itself up and needs nothing.

**Updates.** `git pull && docker compose up -d --build`; with the image
from Docker Hub `docker compose pull && docker compose up -d`. The image is
always a release, `git pull` also brings what is not released yet. Missing
database columns are added at startup, the same as anywhere else (and so is the
renaming of the database to English names on the first start of 1.9.0, with
its backup). The **Update and
restart** button in the app is for installations from git. In a container
it would update the code inside a layer that disappears with the next
build, so it stays off.

---

## Reverse proxy

Only needed for HTTPS, or for a hostname instead of a port. Examples are in
`deploy/`: `nginx.conf.example`, `Caddyfile.example`,
`apache.conf.example`.

Set `SECURE_COOKIES=1` and `FORWARDED_ALLOW_IPS=127.0.0.1` in `.env`.

The second one matters beyond logs. Without it every request looks like it
comes from the proxy, so one failed-login block locks out everybody.

**In Docker `127.0.0.1` never matches.** Inside the container the proxy's
connection comes from the Docker network: from its gateway (for example
`172.18.0.1`) when the proxy runs on the host, from the proxy container's
address when it runs in a container of its own. Put in that network, e.g.
`FORWARDED_ALLOW_IPS=172.16.0.0/12` (the range of Docker's default
networks) or the exact subnet from `docker network inspect`. Never `*`:
then anybody can write any address into `X-Forwarded-For`. To check it,
sign in with a wrong password once: **Settings → Log** shows
`sign-in failed from …` with your own address, not the gateway's.

**When a block locks everybody out**, administrator included, lift it
without signing in:

```bash
.venv/bin/python manage.py unblock --all          # git installation
docker compose exec -u jellyscope jellyscope python manage.py unblock --all
```

`manage.py blocks` lists them first.

On the proxy side, two things are easy to miss. Both are already in the
example configs:

- **An upload limit of at least 200 MB**, which is what the app accepts for
  a history import. With a lower limit the proxy rejects the file, and the
  error comes from nginx, not from Jellyscope.
  (`client_max_body_size 200M`, `LimitRequestBody 209715200`; Caddy needs
  nothing.)
- **Pass the headers** `Host`, `X-Real-IP`, `X-Forwarded-For` and
  `X-Forwarded-Proto`. Without the last one the app builds `http://` links
  on an HTTPS site.

---

## Access to media files

Only when the data source is **ffprobe** (**Settings → Data collection**);
`install.sh` has already put `ffmpeg` in place for you. Jellyscope then
reads the files itself and has to see the same paths Jellyfin does. When
they differ, typically with Jellyfin in Docker, fill in **Path mapping** in
the same section:

```json
[{"from": "/media", "to": "/mnt/media"}]
```

Read access is enough; the app never writes to media files.

---

## PostgreSQL

Optional. In **Settings → Database**, fill in the connection, press *Save*
and choose *Copy the data and save* in the window; Jellyscope restarts on
the new database by itself.

```sql
CREATE USER jellyscope WITH PASSWORD '...';
CREATE DATABASE jellyscope OWNER jellyscope;
```

`install.sh` installs the `psycopg` driver for you. When it could not (it
says so, and SQLite keeps working), add it by hand into the same
virtualenv the app runs in:

```bash
/opt/jellyscope/.venv/bin/python -m pip install -r /opt/jellyscope/requirements-postgres.txt
```

Backups use `pg_dump`, which is **not** part of the installation. It comes
with the PostgreSQL client tools (`sudo apt install postgresql-client`).
It can only dump a server of the same or an older version, so the client
must be at least as new as the server. Without a usable `pg_dump` the app
falls back to its own export, which is plain SQL and restores the same
way.

---

## Backups

In **Settings → Tasks and backups**, pick a folder and a time. The backup
runs daily and keeps as many copies as you set. Each one can be
downloaded, deleted or restored from the same page, and restoring saves the
current state first. The rotation deletes only files named the way
Jellyscope names them (`jellyscope-<date>-<time>…`): a copy renamed to
something else stays.

Every SQLite backup is checked. When the database file is damaged (a dying
disk, a power cut), the backup fails with that reason and no older one is
deleted, so watch the task's last run, or have it reported by a
[webhook](README.md#webhooks) (`jellyscope.task.failed`).

On PostgreSQL a backup holds Jellyscope's own tables and the views made over
them, nothing of another application in the same database.

Two files belong in your own backups next to the database:

- `.env`
- `data/secret_key` (when `.env` has no `SECRET_KEY`)

Without them everyone has to sign in again after a restore.

---

## When it will not start

```bash
systemctl --user status jellyscope       # or: sudo systemctl status jellyscope
journalctl --user -u jellyscope -n 50
# supervisord:
sudo supervisorctl status jellyscope && sudo tail -n 50 /opt/jellyscope/data/logs/err.log
```

The app's own log is `data/logs/jellyscope.log`, readable from
**Settings → Log** with secrets masked.

| Symptom | Cause |
|---|---|
| `ModuleNotFoundError` | The process manager runs the system Python: use the full path to `.venv/bin/python`. Or the system was upgraded and its Python with it: `bash deploy/install.sh` puts the packages into `.venv` again. |
| Nothing on `:8097` | `HOST=127.0.0.1` and you are connecting from elsewhere. |
| The page says the database file is damaged | Stop the app, move the file away with its `-wal` and `-shm`, copy a backup under its name and start again. |
| Signed out after every restart | No `SECRET_KEY` and `data/` is not writable. |
| Nobody can sign in | `SECURE_COOKIES=1` without working HTTPS. |
| Daily totals off by hours | Wrong `TZ` in the service config. |
| The Update button says there are local changes, but `git status` is clean | 1.9.5 or 1.10.0 under supervisord without `HOME`: add the home of the account it runs as to `environment=` (`HOME="/home/<user>"`, or `HOME="/opt/jellyscope"` for the `jellyscope` account) and run `sudo supervisorctl reread && sudo supervisorctl update`. |

---

## Manual installation

The script does not install supervisord either way. Add `supervisor` to
the line below only if you have no systemd.

```bash
sudo apt update && sudo apt install git python3 python3-venv ffmpeg
sudo mkdir -p /opt/jellyscope && sudo chown "$USER" /opt/jellyscope
git clone https://github.com/SpeeDFireCZE/jellyscope.git /opt/jellyscope && cd /opt/jellyscope

python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m pip install -r requirements-postgres.txt   # only for PostgreSQL
cp .env.example .env
# The example already has an empty SECRET_KEY= line - rewrite it rather
# than adding a second one, or the empty one wins.
sed -i "s|^SECRET_KEY=.*|SECRET_KEY=$(python3 -c 'import secrets; print(secrets.token_hex(32))')|" .env

# the account the templates below run it as, and the folders it writes into:
# without data/logs neither systemd nor supervisord starts it
mkdir -p data/logs
sudo useradd --system --home /opt/jellyscope --shell /usr/sbin/nologin jellyscope
sudo chown -R jellyscope:jellyscope /opt/jellyscope

# one of the two, not both
sudo cp deploy/jellyscope.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now jellyscope

sudo cp deploy/jellyscope.conf /etc/supervisor/conf.d/
sudo supervisorctl reread && sudo supervisorctl update
```

Both templates assume `/opt/jellyscope` and a `jellyscope` user. Adjust
the paths, `User=` and `Group=` (`user=` and `HOME` in supervisord's) if you
installed elsewhere or run it as yourself.
Five settings in them are not obvious:

| Setting | Why |
|---|---|
| full path to `.venv/bin/python` | Process managers do not know your `PATH`. |
| `TZ=Europe/Prague` | Daily totals are grouped by local time. |
| `stopasgroup=true` / `KillMode=control-group` | Stops `ffprobe` and `pg_dump` children too. |
| `autorestart=true` / `Restart=always` | Comes back after a crash. |
| `HOME=` in supervisord's `environment=` | supervisord keeps its own `HOME` (`/root`) for a program with `user=`, and git then warns that it may not read its configuration. systemd sets `HOME` from `User=` by itself. |

---

## Three notes

**The Restart button** in Settings replaces the process (`execve`), so it
works without a process manager. It restarts Jellyscope, never Jellyfin.

**One process only.** The scheduler, the collector and the "a task is
running" flag live in memory, so two workers would run every task twice.
`run.py` starts one worker on purpose.

**No SQLite on a network drive** (NFS, SMB). File locking is unreliable
there and the database can get corrupted. Use a local disk, or PostgreSQL.
