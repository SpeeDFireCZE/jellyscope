"""The demo's public account signs in without a brake - in the demo mode only (login.py sends it here).

Its name and password stand on the demo's sign-in page (demodata.DEMO_USERNAME / DEMO_PASSWORD), so a brake protects
nothing there and would only let one visitor lock it for everybody: behind a proxy that does not pass the visitor's
address they all share one, and an address's block may be permanent, with nobody able to lift it in a demo (the owner,
21. 12. 2026). Outside the demo mode that account does not sign in at all (accounts.authenticate).

A part of the web package (see jellyscope/web/__init__.py)."""
from __future__ import annotations

import asyncio
import hmac

from fastapi import Request
from fastapi.responses import RedirectResponse

from .. import access, accounts, i18n, navigation
from .base import config, start_session, templates

# Sign-ins under way (they run on the event loop: the count needs no lock). With no brake, a burst of sign-ins with the
# public password queued up in the shared thread pool, ahead of every other task (the review of 1.10.2). Above the
# ceiling a sign-in is refused at once and nothing is stored: a moment later it goes through.
SIGN_INS_AT_ONCE = 4
_signing_in = 0


def is_public_demo(username: str) -> bool:
    """The demo's public account, in the demo - by the account's own name, as the database finds it ("DEMO" too)."""
    from ..demodata import DEMO_USERNAME

    if not config.demo_mode or "\x00" in username:
        return False
    account = accounts.get_by_name(username)
    return account is not None and account["username"] == DEMO_USERNAME


async def sign_in(request: Request, username: str, password: str):
    """A wrong password is refused at once: the right one is known, so nothing is guessed, and no hash is spent on it.
    The right one is hashed once while the stored hash stays the same (accounts._password_fits), and at most
    SIGN_INS_AT_ONCE sign-ins run at once."""
    global _signing_in
    from ..demodata import DEMO_PASSWORD

    if not hmac.compare_digest(password.encode("utf-8"), DEMO_PASSWORD.encode("utf-8")):
        return _refused(request, username, i18n.translate("Wrong username or password."), 401)
    if _signing_in >= SIGN_INS_AT_ONCE:
        return _refused(request, username,
                        i18n.translate("Too many people are signing in right now. Try again in a moment."), 429)
    _signing_in += 1
    try:
        account = await asyncio.to_thread(accounts.authenticate, username, password)
    finally:
        _signing_in -= 1
    if account is None:
        return _refused(request, username, i18n.translate("Wrong username or password."), 401)
    start_session(request, account)
    return RedirectResponse(navigation.default_page_url(account), status_code=303)


def _refused(request: Request, username: str, error: str, status: int):
    """The sign-in page again, with the error."""
    return templates.TemplateResponse(
        request, "login.html", {"error": error, "username": username, "jellyfin_login": access.login_enabled()},
        status_code=status)
