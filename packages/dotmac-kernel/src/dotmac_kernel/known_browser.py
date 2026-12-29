"""Known browsers: a signed cookie saying this browser signed in to this account.

It exists so an account-wide sign-in limit (a stranger guessing from many
addresses) cannot lock the owner out: a browser that signed in before is not
subject to the account-wide limit. The cookie holds NO secret of the person:

    <browser id>.<signature>

where the signature is an HMAC, under the deployment's session secret, over the
scope (tenant or platform), a pseudonym of the account, the browser id and a
STAMP the caller reads from the account's current credential. The stamp is never
in the cookie, so it cannot be read from it; when the credential changes the stamp
changes and every such cookie stops verifying (a password change revokes them all).
Nothing here is a session: a known browser still has to give the right password.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets

from fastapi import Request
from starlette.responses import Response

from dotmac_kernel.config import settings
from dotmac_kernel.middleware.rate_limit import browser_over_limit

COOKIE_PREFIX = "dmkb_"


def _secret() -> bytes:
    return settings.session_hash_secret.encode()


def account_name(scope: str, account: str) -> str:
    """A pseudonym for one account in one scope (tenant id or `platform`)."""
    return hmac.new(
        _secret(), f"kb-account|{scope}|{account}".encode(), hashlib.sha256
    ).hexdigest()[:32]


def cookie_name(name: str) -> str:
    return COOKIE_PREFIX + name[:16]


def _signature(scope: str, name: str, browser: str, stamp: str) -> str:
    material = f"kb1|{scope}|{name}|{browser}|{stamp}".encode()
    return hmac.new(_secret(), material, hashlib.sha256).hexdigest()


def recognised(request: Request, *, scope: str, account: str, stamp: str) -> bool:
    """True when this browser carries a cookie for this account that still matches
    the account's current stamp."""
    name = account_name(scope, account)
    value = request.cookies.get(cookie_name(name))
    browser, _, signature = (value or "").partition(".")
    if not browser or not signature:
        return False
    return hmac.compare_digest(signature, _signature(scope, name, browser, stamp))


def admitted_over_the_wide_limit(
    request: Request, *, scope: str, account: str, stamp: str | None
) -> bool:
    """May this attempt go on although the account is over its account-wide budget?

    Only a known browser (cookie valid for the account's current stamp) within the
    browser's own budget. Everything else is a stranger and gets the ordinary
    refusal. Raises `AccountAttemptUnavailable` if the store cannot count.
    """
    if stamp is None or not recognised(
        request, scope=scope, account=account, stamp=stamp
    ):
        return False
    name = account_name(scope, account)
    browser = request.cookies.get(cookie_name(name), "").partition(".")[0]
    return not browser_over_limit(request, name, browser)


def remember(
    response: Response,
    request: Request,
    *,
    scope: str,
    account: str,
    stamp: str,
    secure: bool,
) -> None:
    """Set (or refresh) the cookie for this account on a successful sign-in."""
    name = account_name(scope, account)
    existing = request.cookies.get(cookie_name(name), "").partition(".")[0]
    browser = existing if 8 <= len(existing) <= 64 else secrets.token_urlsafe(16)
    response.set_cookie(
        key=cookie_name(name),
        value=f"{browser}.{_signature(scope, name, browser, stamp)}",
        max_age=settings.known_browser_max_age_seconds,
        httponly=True,
        secure=secure or settings.is_production,
        samesite="lax",
        path="/",
    )


__all__ = [
    "account_name",
    "admitted_over_the_wide_limit",
    "cookie_name",
    "recognised",
    "remember",
]
