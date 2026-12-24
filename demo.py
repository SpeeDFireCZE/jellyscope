"""The demo mode - runs Jellyscope with made-up data.

What it is for: clicking through the application before you connect it to
your Jellyfin. It needs no API key, no .env file, nothing.

    python demo.py

Then open http://127.0.0.1:8098

Everything is stored into data/demo.db. To start anew, delete that file.
Your real data (data/jellyscope.db) do not change by it in any way.
"""

from __future__ import annotations

import os

# Setting the environment MUST come before importing the application - the
# configuration is loaded at import and does not change after that.
os.environ["DATABASE_PATH"] = "data/demo.db"
os.environ["JELLYFIN_URL"] = "http://127.0.0.1:1"   # broken on purpose
os.environ["JELLYFIN_API_KEY"] = "ukazkovy-rezim-bez-serveru"
# No SECRET_KEY of its own: like run.py, the sign-in cookies are signed with the key generated into
# data/secret_key at the first start. A key written here would stand in the public source (audit 14 Dec 2026,
# A9-12), and SECURITY.md promises there is none.
# The demo mode: the collector does not start (there is nobody to ask)
# and the made-up "now playing" thus stays visible on the Overview.
os.environ["JELLYSCOPE_DEMO"] = "1"
# The address and the port can be overridden from the environment. The
# default 127.0.0.1 is on purpose: a demo on your own machine should not
# listen to the network.
os.environ.setdefault("HOST", "127.0.0.1")
os.environ.setdefault("PORT", "8098")

import run  # noqa: E402

if __name__ == "__main__":
    print("Preparing the demo... Stop it with Ctrl+C.", flush=True)
    # Without the line for every request: the address and the sign-in would scroll away.
    raise SystemExit(run.main(log_level="warning"))
