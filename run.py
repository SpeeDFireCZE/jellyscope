"""The Jellyscope launcher.

This is the file you run:  python run.py

It does nothing else than load the configuration, prepare the database and
hand the reins to uvicorn — the server that serves our web application.
"""

from __future__ import annotations

import os
import sys

import uvicorn

from jellyscope.config import forgiving_output, load_config


def _outage_mode(config, error: Exception) -> int:
    """A substitute server that only explains why the application is not running.

    Apart from `main`, so it is plain at first sight that nothing else starts
    in this mode - no collector, no tasks. Only the page.
    """
    from jellyscope import outage

    # A server that cannot be reached may come up a moment later (a host's reboot): the page tries it again and
    # starts the application by itself (the final review of 14 Dec 2026). Anything else waits for a person.
    recheck = outage.database_answers if getattr(error, "retry", False) else None
    print(f"A stand-in page runs at  http://{config.host}:{config.port}")
    if recheck:
        print(f"The database is tried again every {outage.RECHECK_SECONDS} s; the application starts once it answers.")
    else:
        print("Once that is fixed, restart the application.")
    uvicorn.run(outage.app(error, recheck), host=config.host, port=config.port,
                log_level="warning", use_colors=False)
    return 1


def main(log_level: str = "info") -> int:
    forgiving_output()
    # Everything the app creates is for its user only: the database holds the apps' keys and passwords readably,
    # the logs and backups the same. With the usual umask 022 they were readable to every account on the machine.
    os.umask(0o077)
    config = load_config()

    # We prepare the database already here, not only in web/start.py. Thanks
    # to that we can print right away what state the application is in - and
    # a possible error shows in the log at the start, not only at the first request.
    from jellyscope import accounts, applog, db

    # The log file first: this init_db is the one that converts an old database to English names, and
    # its summary is what README and update.sh send people to the log for. (The web's start calls
    # setup() again - it keeps the handler it has.)
    applog.setup()
    try:
        added = db.init_db()
    except db.DatabaseUnavailable as error:
        # Without the database nothing can be done. But ending means that
        # nothing stays in the container but a record in the log nobody went
        # to look at: the browser shows only "cannot connect". So the
        # application starts and answers every address with one page that
        # says what happened and what to do about it - see jellyscope/outage.py.
        print()
        print(str(error))
        print()
        return _outage_mode(config, error)
    if added:
        print(f"Columns added to the database: {', '.join(added)}")

    from jellyscope import __version__, demodata, services

    # The demo mode (demo.py, or JELLYSCOPE_DEMO=1 in a container): nothing is
    # stored in it, not even an administrator could be created, so the data
    # are prepared here. Switched off, its made-up data go out of the way.
    demo = None
    if config.demo_mode:
        try:
            demo = demodata.prepare()
        except demodata.NotADemoDatabase as refusal:
            # Not the demo's database - it would be wiped (audit 14 Dec 2026, A9-02). Said where it is read: the
            # log of the container or the service.
            print(f"Jellyscope does not start in the demo mode: {refusal}", file=sys.stderr)
            return 1
    else:
        aside = demodata.put_aside_when_switched_off()
        if aside is not None:
            db.init_db()
            print(f"The database held only the demo's made-up data. It was put aside as {aside}, and Jellyscope starts with an empty one.")

    # The version right on the first line: in a container `docker compose logs`
    # is the only place where it can be found out whether what a person copied
    # a moment ago is running - the image does not rebuild by itself.
    print(f"Jellyscope {__version__} starts at  http://{config.host}:{config.port}")
    print(f"Database:               {db.database_config().describe()}")

    if demo is not None:
        print("Demo:                   " + (
            f"{demo['items']} titles, {demo['plays']} playbacks prepared"
            if demo["items"] else "the made-up data is in the database already")
            + " (nothing is stored in it)")
        print(f"Sign in:                {demodata.DEMO_USERNAME} / {demodata.DEMO_PASSWORD}")
        # The made-up *Arr apps and Seerr the demo connected, with what each
        # holds - also when an earlier start made them.
        from jellyscope import demo_apps

        apps = demo_apps.summary()
        if apps:
            print("Made-up apps:           " + ", ".join(
                f"{name} ({records} records)" for name, records in apps.items()))

    # Neither Jellyfin's address nor the API key are in .env - they are set in
    # the application (Settings -> Connection to Jellyfin). An empty connection
    # is therefore NOT a reason to refuse the start: the user needs to get into
    # the interface to fill it in. We only point it out. The demo's Jellyfin is
    # made up inside the process: its address is no server to try.
    jellyfin_url, jellyfin_key = db.jellyfin_connection()
    if demo is not None:
        print("Jellyfin:               made up inside the demo (nothing goes to the network)")
    elif jellyfin_url and jellyfin_key:
        # Without a name and password in the address: this goes to the log of the service or the container (A9-09).
        print(f"Jellyfin:               {services.shown_address(jellyfin_url)}")
    else:
        print("Jellyfin:               not set "
              "- fill it in under Settings -> Jellyfin")

    if accounts.any_exists():
        print(f"Accounts:               {accounts.count()} (sign in with yours)")
    else:
        print("Accounts:               none "
              "- the first visit creates the administrator")

    # Behind a reverse proxy the real address of the client is needed and
    # whether the connection came over HTTPS. The proxy sends it in the
    # X-Forwarded-* headers, but they may be trusted only when we know they
    # came from our proxy - otherwise anybody could forge them.
    forwarded = config.forwarded_allow_ips
    if forwarded:
        print(f"Trusted proxies:        {forwarded}")
    if config.secure_cookies:
        print("Cookies:                over HTTPS only (SECURE_COOKIES)")

    uvicorn.run(
        "jellyscope.web:app",
        host=config.host,
        port=config.port,
        # reload=True would be handy during development, but it breaks the data
        # collector running in the background (it starts the application
        # twice), so we leave it off here.
        reload=False,
        log_level=log_level,
        proxy_headers=bool(forwarded),
        forwarded_allow_ips=forwarded or None,
        # Without colour escape sequences - in supervisord's log they would only get in the way.
        use_colors=False,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
