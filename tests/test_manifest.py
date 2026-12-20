"""Install as an app: the web manifest and its icons (jellyscope/static/manifest.webmanifest, static/icons/).

A phone adds Jellyscope to its home screen with its own icon and opens it on the whole screen. Without a service
worker on purpose - the app does not work offline and the phone keeps no private data.

Run: .venv/bin/python tests/test_manifest.py
"""
from __future__ import annotations

import asyncio
import json
import os
import struct
import sys
import tempfile
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))
sys.path.insert(0, str(PROJECT / "tests"))

_tmp = tempfile.mkdtemp()
os.environ["JELLYFIN_URL"] = "http://127.0.0.1:1"
os.environ["JELLYFIN_API_KEY"] = "test-key"
os.environ["JELLYSCOPE_HOME"] = _tmp
os.environ["DATABASE_PATH"] = str(Path(_tmp) / "manifest.db")
os.environ["SECRET_KEY"] = "test-secret-key"
os.environ["JELLYSCOPE_DEMO"] = "0"

from fastapi.testclient import TestClient  # noqa: E402

try:
    import _browser  # noqa: E402 - dev only (not in prod, whose CI has no Chrome)
except ImportError:
    _browser = None
from jellyscope import accounts, db, web  # noqa: E402

failures = 0


def check(condition: bool, label: str, detail: str = "") -> None:
    global failures
    print(f"{'OK    ' if condition else 'FAIL  '} {label} {detail}")
    if not condition:
        failures += 1


STATIC = PROJECT / "jellyscope" / "static"
manifest_file = STATIC / "manifest.webmanifest"
check(manifest_file.is_file(), "the manifest exists")
manifest = json.loads(manifest_file.read_text(encoding="utf-8")) if manifest_file.is_file() else {}
check(manifest.get("name") == "Jellyscope" and manifest.get("short_name") == "Jellyscope", "its name")
check(manifest.get("start_url") == "/" and manifest.get("scope") == "/" and manifest.get("display") == "standalone",
      "it opens the app's start page on the whole screen")
check(str(manifest.get("theme_color", "")).startswith("#") and str(manifest.get("background_color", "")).startswith("#"),
      "it has the app's colours")


def png_size(path: Path) -> tuple[int, int] | None:
    data = path.read_bytes()[:24] if path.is_file() else b""
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    return struct.unpack(">II", data[16:24])


icons = manifest.get("icons") or []
wanted = {("192x192", "any"), ("512x512", "any"), ("512x512", "maskable")}
seen = {(icon.get("sizes"), icon.get("purpose", "any")) for icon in icons}
check(wanted <= seen, "icons 192 and 512 px and a maskable one of 512 px", repr(sorted(seen)))
for icon in icons:
    size = png_size(STATIC / icon["src"].removeprefix("/static/"))
    width, height = (int(n) for n in icon["sizes"].split("x"))
    check(icon.get("type") == "image/png" and size == (width, height), f"the icon {icon['src']} is a PNG of its size",
          repr(size))
check(png_size(STATIC / "icons" / "apple-touch-icon.png") == (180, 180), "the iPhone's icon of 180 px")

db.init_db()
anonymous = TestClient(web.app)
served = anonymous.get("/static/manifest.webmanifest")
check(served.status_code == 200 and served.headers.get("content-type", "").startswith("application/manifest+json"),
      "the manifest goes without signing in, as a manifest", f"{served.status_code} {served.headers.get('content-type')}")
check(anonymous.get("/static/icons/icon-192.png").status_code == 200, "an icon goes without signing in")
policy = served.headers.get("content-security-policy", "") or anonymous.get("/login").headers.get("content-security-policy", "")
check("default-src 'self'" in policy and "manifest-src 'none'" not in policy, "the security policy lets the manifest in")


def head_ok(html: str) -> bool:
    return ('rel="manifest" href="/static/manifest.webmanifest' in html and 'rel="apple-touch-icon"' in html
            and 'name="theme-color"' in html)


check(head_ok(anonymous.get("/login").text), "the sign-in page links the manifest, the iPhone icon and the colour")
accounts.create("admin", "longpassword", is_admin=True)
admin = TestClient(web.app)
admin.post("/login", data={"username": "admin", "password": "longpassword"})
check(head_ok(admin.get("/settings").text), "a page of the app links them too")


async def browser_check() -> None:
    import websockets

    address, server = _browser.start_app(web.app)
    chrome, ws_address = await _browser.open_chrome()
    try:
        async with websockets.connect(ws_address, max_size=50_000_000) as ws:
            page = _browser.Browser(ws)
            await page.enable()
            await page.command("Page.navigate", url=f"{address}/login")
            await asyncio.sleep(1.5)
            answer = await page.command("Page.getAppManifest")
            check("/static/manifest.webmanifest" in answer.get("url", "") and not answer.get("errors"),
                  "Chromium reads the manifest without errors", repr(answer.get("errors")))
            installable = await page.command("Page.getInstallabilityErrors")
            errors = [e.get("errorId") for e in installable.get("installabilityErrors", [])]
            check(errors == [], "Chromium can install it - no service worker needed", repr(errors))
    finally:
        chrome.kill()
        server.should_exit = True


if _browser is not None and _browser.is_available():
    asyncio.run(browser_check())
else:
    print("OK     (no Chromium or no browser helper - the browser's reading of the manifest skipped)")

print(f"\nDONE - failures: {failures}")
sys.exit(1 if failures else 0)
