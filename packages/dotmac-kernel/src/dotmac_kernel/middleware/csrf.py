"""Signed, session-bound CSRF protection for declared browser routes.

The middleware issues/rotates a token on safe browser requests. Applicability
is explicit: the browser-surface runtime adds :func:`require_csrf` to every
composed route, and that dependency validates every unsafe method whether or
not the request happened to carry another cookie. Bearer/API routes receive no
such dependency and are therefore not classified by URL-prefix guesses.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from collections.abc import Sequence
from dataclasses import dataclass
from urllib.parse import urlsplit

from fastapi import HTTPException, Request, status
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from dotmac_kernel.signed_in import (
    SignedInPerson,
    ask_before_session,
    person_source,
)

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "TRACE"})
CSRF_COOKIE = "csrf_token"
CSRF_HOST_COOKIE = "__Host-csrf_token"
CSRF_HEADER = "x-csrf-token"
CSRF_FORM_FIELD = "csrf_token"
CSRF_PROTECTED_ATTR = "dotmac_csrf_protected"
#: `request.state` attribute: the sign-in a token belongs to, when the app says.
_SESSION_ATTR = "_dotmac_csrf_session"
#: A form is read before anyone is known (the token is one of its fields), so
#: what it may weigh and hold is limited while it is read.
MAX_FORM_BYTES = 110 * 1024 * 1024
MAX_FORM_FILES = 20
#: A form without files is held in memory whole, and its fields aren't counted.
MAX_PLAIN_FORM_BYTES = 2 * 1024 * 1024
#: A body that is no form; what the descriptor's front server allows by default.
MAX_BODY_BYTES = 10 * 1024 * 1024
_FILE_FORM = "multipart/form-data"
_PLAIN_FORM = "application/x-www-form-urlencoded"


def _bounded(receive: Receive, most: int) -> Receive:
    """``receive``, refusing as soon as the body passes ``most`` bytes."""
    read = 0

    async def counted() -> Message:
        nonlocal read
        message = await receive()
        if message["type"] == "http.request":
            read += len(message.get("body", b""))
            if read > most:
                raise HTTPException(413, "What was sent is too large.")
        return message

    return counted


class CSRFValidationError(HTTPException):
    """The request reached a CSRF-protected unsafe browser operation."""

    def __init__(self) -> None:
        super().__init__(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="CSRF check failed",
        )


@dataclass(frozen=True, slots=True)
class CSRFTokenSigner:
    secret: bytes
    max_age_seconds: int
    session_cookie_names: tuple[str, ...]

    @classmethod
    def build(
        cls,
        *,
        secret: str,
        max_age_seconds: int,
        session_cookie_names: Sequence[str],
    ) -> CSRFTokenSigner:
        if not secret:
            raise ValueError("CSRF signing secret must not be empty")
        if max_age_seconds < 1:
            raise ValueError("CSRF token max age must be positive")
        return cls(
            secret=secret.encode("utf-8"),
            max_age_seconds=max_age_seconds,
            session_cookie_names=tuple(session_cookie_names),
        )

    def _binding(self, request: Request) -> str:
        session = getattr(getattr(request, "state", None), _SESSION_ATTR, None)
        if session is not None:
            return hmac.new(
                self.secret, b"person\0" + session.encode("utf-8"), hashlib.sha256
            ).hexdigest()
        material = "\0".join(
            f"{name}={request.cookies.get(name, '')}"
            for name in self.session_cookie_names
        ).encode("utf-8")
        return hmac.new(
            self.secret, b"session\0" + material, hashlib.sha256
        ).hexdigest()

    def issue(self, request: Request, *, now: int | None = None) -> str:
        issued_at = int(time.time()) if now is None else now
        payload = f"{issued_at}.{secrets.token_urlsafe(32)}.{self._binding(request)}"
        signature = hmac.new(
            self.secret, payload.encode("utf-8"), hashlib.sha256
        ).hexdigest()
        return f"{payload}.{signature}"

    def valid(self, request: Request, token: str | None) -> bool:
        issued_at = self._signed_for(request, token)
        if issued_at is None:
            return False
        return 0 <= int(time.time()) - issued_at <= self.max_age_seconds

    def same_sign_in(self, request: Request, token: str | None) -> bool:
        """Whether this token was issued to the present sign-in, however long
        ago. Never a proof by itself: `valid` is."""
        return self._signed_for(request, token) is not None

    def _signed_for(self, request: Request, token: str | None) -> int | None:
        """When the token was issued, or None unless it is ours and bound to the
        present sign-in."""
        if not token:
            return None
        try:
            issued_raw, nonce, binding, supplied = token.split(".", 3)
            issued_at = int(issued_raw)
        except (TypeError, ValueError):
            return None
        if not nonce:
            return None
        if not hmac.compare_digest(binding, self._binding(request)):
            return None
        payload = f"{issued_raw}.{nonce}.{binding}"
        expected = hmac.new(
            self.secret, payload.encode("utf-8"), hashlib.sha256
        ).hexdigest()
        return issued_at if hmac.compare_digest(expected, supplied) else None


class CSRFMiddleware:
    """Issue signed double-submit tokens; validation belongs to dependencies."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        enabled: bool = True,
        secret: str | None = None,
        production: bool = False,
        max_age_seconds: int = 7200,
        session_cookie_names: Sequence[str] = (),
        cookie_name: str | None = None,
        max_form_bytes: int = MAX_FORM_BYTES,
        max_plain_form_bytes: int = MAX_PLAIN_FORM_BYTES,
        max_body_bytes: int = MAX_BODY_BYTES,
    ) -> None:
        self.app = app
        self.max_form_bytes = max_form_bytes
        self.max_plain_form_bytes = max_plain_form_bytes
        self.max_body_bytes = max_body_bytes
        self.enabled = enabled
        self.production = production
        if secret is None:
            # Compatibility for direct middleware consumers. The application
            # factory always passes the dedicated setting explicitly.
            from dotmac_kernel.config import settings

            secret = settings.csrf_secret
        self.signer = CSRFTokenSigner.build(
            secret=secret,
            max_age_seconds=max_age_seconds,
            session_cookie_names=session_cookie_names,
        )
        if cookie_name is None:
            self.cookie_name = CSRF_HOST_COOKIE if production else CSRF_COOKIE
        else:
            self.cookie_name = f"__Host-{cookie_name}" if production else cookie_name

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request = Request(scope, receive)
        sent = request.headers.get("content-type", "").lower()
        if sent.startswith(_FILE_FORM):
            receive = _bounded(receive, self.max_form_bytes)
        elif sent.startswith(_PLAIN_FORM):
            receive = _bounded(receive, self.max_plain_form_bytes)
        else:
            receive = _bounded(receive, self.max_body_bytes)
        request.state.csrf_enabled = self.enabled
        request.state.csrf_signer = self.signer
        request.state.csrf_cookie_name = self.cookie_name
        existing = request.cookies.get(self.cookie_name)
        valid_existing = self.enabled and self.signer.valid(request, existing)
        token = existing if valid_existing else self.signer.issue(request)
        request.state.csrf_token = token
        request.state.csrf_token_is_new = not valid_existing

        async def send_with_csrf(message: Message) -> None:
            set_cookie = (
                self.enabled
                and request.method in SAFE_METHODS
                and getattr(request.state, "csrf_required", False)
                and request.state.csrf_token_is_new
            )
            # An answer that only leads to the sign-in draws no form. Replacing the
            # token there would refuse the form still open once it is renewed.
            if (
                set_cookie
                and message["type"] == "http.response.start"
                and not (
                    existing
                    and (300 <= message["status"] < 400 or message["status"] == 401)
                )
            ):
                current = request.state.csrf_token
                cookie = (
                    f"{self.cookie_name}={current}; Path=/; SameSite=lax; "
                    f"Max-Age={self.signer.max_age_seconds}"
                    + ("; Secure" if self.production else "")
                )
                headers = list(message.get("headers", []))
                headers.append((b"set-cookie", cookie.encode("latin-1")))
                message["headers"] = headers
            await send(message)

        await self.app(scope, receive, send_with_csrf)


def _origin_tuple(
    scheme: str, hostname: str, port: int | None
) -> tuple[str, str, int | None]:
    normalized_scheme = scheme.lower()
    if port == (443 if normalized_scheme == "https" else 80):
        port = None
    return normalized_scheme, hostname.lower(), port


def _request_origin(request: Request) -> tuple[str, str, int | None] | None:
    forwarded_proto = request.headers.get("x-forwarded-proto", "")
    scheme = forwarded_proto.split(",", 1)[0].strip() or request.url.scheme
    try:
        host = urlsplit(f"//{request.headers.get('host', '')}")
        if not host.hostname:
            return None
        return _origin_tuple(scheme, host.hostname, host.port)
    except ValueError:
        return None


def _submitted_origin(value: str) -> tuple[str, str, int | None] | None:
    parsed = urlsplit(value)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return None
    try:
        return _origin_tuple(parsed.scheme, parsed.hostname, parsed.port)
    except ValueError:
        return None


def _valid_request_provenance(request: Request) -> bool:
    """Reject explicit cross-site evidence without treating absence as proof.

    Origin, Referer and Fetch Metadata are defence in depth over the signed
    token. Older browsers and non-browser contract clients may omit them, so
    missing headers remain acceptable; a present contradictory header does not.
    """

    if request.headers.get("sec-fetch-site", "").lower() == "cross-site":
        return False
    supplied = request.headers.get("origin")
    if supplied is None:
        supplied = request.headers.get("referer")
    if supplied is None:
        return True
    origin = _submitted_origin(supplied)
    return origin is not None and origin == _request_origin(request)


def _bind_to_person(request: Request, signer: CSRFTokenSigner, cookie: str) -> None:
    """Tie the token to the app's sign-in instead of its cookies.

    An app may renew its sign-in cookie every few minutes. A token tied to that
    cookie would refuse a form that was open meanwhile."""
    person = ask_before_session(request)
    session = person.session_ref if isinstance(person, SignedInPerson) else None
    if type(session) is not str or not session:
        return
    setattr(request.state, _SESSION_ATTR, session)
    existing = request.cookies.get(cookie)
    valid = signer.valid(request, existing)
    request.state.csrf_token = existing if valid else signer.issue(request)
    request.state.csrf_token_is_new = not valid


async def require_csrf(request: Request) -> None:
    """Validate header or hidden-form proof on every unsafe browser request."""

    request.state.csrf_required = True
    enabled = getattr(request.state, "csrf_enabled", None)
    if not isinstance(enabled, bool):
        raise RuntimeError(
            "CSRF-protected route requires CSRFMiddleware in the application stack"
        )
    if not enabled:
        return
    signer = getattr(request.state, "csrf_signer", None)
    cookie_name = getattr(request.state, "csrf_cookie_name", None)
    if not isinstance(signer, CSRFTokenSigner) or not isinstance(cookie_name, str):
        raise RuntimeError("CSRFMiddleware did not install its validation state")
    if person_source(request) is not None:
        await run_in_threadpool(_bind_to_person, request, signer, cookie_name)
    if request.method in SAFE_METHODS:
        return
    cookie_token = request.cookies.get(cookie_name)
    # the first reading of the form: the limit on files holds for all later ones
    form = await request.form(max_files=MAX_FORM_FILES)
    # a page that takes its fields as parameters had the form read before this
    if sum(isinstance(v, UploadFile) for _, v in form.multi_items()) > MAX_FORM_FILES:
        raise HTTPException(400, "Too many files were sent.")
    own = form.get(CSRF_FORM_FIELD)
    own = None if own is None else str(own)
    supplied = request.headers.get(CSRF_HEADER, own)
    # A script sends the browser's present token. The form's own says who had it
    # open: another person who signed in since must not send it as theirs.
    if own is not None and not signer.same_sign_in(request, own):
        raise CSRFValidationError()
    if (
        not cookie_token
        or not supplied
        or not _valid_request_provenance(request)
        or not hmac.compare_digest(cookie_token, supplied)
        or not signer.valid(request, supplied)
    ):
        raise CSRFValidationError()


setattr(require_csrf, CSRF_PROTECTED_ATTR, True)


__all__ = [
    "CSRF_COOKIE",
    "CSRF_FORM_FIELD",
    "CSRF_HEADER",
    "CSRF_HOST_COOKIE",
    "CSRF_PROTECTED_ATTR",
    "CSRFMiddleware",
    "CSRFTokenSigner",
    "CSRFValidationError",
    "require_csrf",
]
