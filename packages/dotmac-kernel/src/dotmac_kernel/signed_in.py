"""The signed-in person port: an app's own sign-in, behind the kernel's guards.

An app that already owns its people and sessions binds ONE `PersonSource` on
`ProductAssemblySpec.person_source`. Every kernel guard then resolves the actor
through it and through nothing else: kernel cookies and tokens are refused. With
no source bound, the kernel's own sign-in path runs unchanged.

The source answers "who is this request?". The kernel keeps the rules that make
that safe (below), and every permission decision still goes through
`dotmac_kernel.deps.authorize_party`.

A `PersonSource` must:

* open its own short database session (never the module's: a commit there would
  drop the tenant setting), and bound its own time: the kernel sets no limit, so
  give every call it makes a timeout of a few seconds at most;
* declare `cookie_names`, every cookie it reads a sign-in from (form tokens are
  bound to them);
* put only unscoped, unexpired grants into `permissions`;
* say which audience each person belongs to ("staff", "customer", ...). It is
  told which audiences the route accepts, and the answer is checked again;
* put into `session_ref` a key of the sign-in that stays the same while its
  cookies are renewed and differs for every sign-in (a session's id, never a
  cookie's value): form tokens are then tied to it, not to the cookies;
* cache nothing between requests, so a revoked person stops at once;
* on `surface="api"`, read the credential from the `Authorization` header. The
  source is not asked about an API call that carries no Bearer header.

It MAY define `rate_limit_subject(request) -> str | None`, so that each person
has a request budget of their own. It runs before every limit and must do no
I/O: return a subject only for a credential it can verify itself (a signed
token), because a value a caller can invent buys a fresh budget. Without it, or
on `None`, requests are counted by address.

The source is asked BEFORE the module's database session is opened, so a slow
source holds no connection of the module's.

A permission covers the whole organisation, so for staff a person holding "read
tickets" reads every ticket in it. Another audience is answered only by data
that is shown to it (``datasets.ShownTo``) and only for the accounts the app
names for the person (``datasets.install_accounts``). The composition refuses a
staff module's screens on a facet that lets in anyone else.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any, Final, Protocol, runtime_checkable
from uuid import UUID

from fastapi import HTTPException, Request, status

from dotmac_kernel.web_surfaces import STAFF

if TYPE_CHECKING:
    from dotmac_kernel.display import DisplaySettings

logger = logging.getLogger(__name__)

#: Methods a read-only person may use, and that need no Authorization header.
READ_METHODS: Final[frozenset[str]] = frozenset({"GET", "HEAD", "OPTIONS"})
#: `app.state` attribute holding the bound source.
STATE_ATTR: Final[str] = "person_source"
#: `app.state` attribute holding the kernel's portal source (``portal_auth``).
PORTAL_STATE_ATTR: Final[str] = "portal_source"
#: `app.state` attributes holding what each surface accepts.
FACET_AUDIENCES_ATTR: Final[str] = "facet_audiences"
API_AUDIENCES_ATTR: Final[str] = "api_audiences"
#: Set on a guard that refuses a request with nobody signed in.
SIGNED_IN_GUARD_ATTR: Final[str] = "_dotmac_signed_in_guard"
#: `request.state` attribute holding the source's answer for this request only.
_ANSWER_ATTR: Final[str] = "_dotmac_person_answer"
#: Set on a guard whose credential a browser never sends by itself, so a route
#: behind it needs no form token.
HEADER_AUTHENTICATED_ATTR: Final[str] = "_dotmac_header_authenticated"


@dataclass(frozen=True, slots=True)
class SignedInPerson:
    """One request's signed-in person. Held in memory for that request only."""

    id: UUID
    tenant_id: UUID
    display_name: str
    email: str | None
    audience: str | None
    permissions: frozenset[str]
    all_permissions: bool = False
    read_only: bool = False
    second_factor_at: datetime | None = None
    on_behalf_of: UUID | None = None
    session_ref: str | None = None
    #: The time zone and date formats the app itself shows this person. None:
    #: the kernel's own display settings.
    display: DisplaySettings | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.id, UUID) or not isinstance(self.tenant_id, UUID):
            raise TypeError("SignedInPerson id and tenant_id must be UUIDs")
        # Exact types: "false" is truthy and a dict of False values "contains"
        # every code, so a loose answer would grant.
        if type(self.all_permissions) is not bool or type(self.read_only) is not bool:
            raise TypeError("SignedInPerson all_permissions/read_only must be bool")
        if not isinstance(self.permissions, set | frozenset | list | tuple) or not all(
            isinstance(code, str) for code in self.permissions
        ):
            raise TypeError("SignedInPerson permissions must be a set of codes")
        if self.all_permissions and self.audience not in (None, STAFF):
            # "Everything" means the staff's rights: nobody else is given it.
            raise TypeError("only staff may hold all_permissions")
        object.__setattr__(self, "permissions", frozenset(self.permissions))


@runtime_checkable
class PersonSource(Protocol):
    """Also asked where present (`person_now`), by jobs and messages:
    ``person_now(db, tenant_id, person_id, audience)``, the person as they are
    now or ``None``; and ``people_with(db, tenant_id, code)``, the ids of who
    holds a right, for telling them."""

    cookie_names: frozenset[str]

    def identify(
        self,
        request: Request,
        *,
        tenant: Any,
        surface: str,
        audiences: frozenset[str],
    ) -> SignedInPerson | None: ...

    def sign_in_url(self, request: Request, *, audiences: frozenset[str]) -> str: ...


def person_source(request: Request) -> PersonSource | None:
    """The app's bound source, or None for the kernel's own sign-in."""

    app = getattr(request, "scope", {}).get("app")
    state = getattr(app, "state", None)
    source = getattr(state, STATE_ATTR, None)
    if source is not None:
        return source
    # The kernel's own portal sign-in answers only where staff are not let in,
    # so staff and portal sign-ins live side by side and never cross.
    portal = getattr(state, PORTAL_STATE_ATTR, None)
    if portal is not None:
        audiences = accepted_audiences(request)
        if audiences and STAFF not in audiences:
            return portal
    return None


def _unavailable(exc: BaseException | None, what: str) -> HTTPException:
    # Never "not signed in" and never allowed. Class names only: a source's
    # exception message can carry a token or a row.
    logger.error(
        "person source %s: %s", what, type(exc).__name__ if exc else "bad answer"
    )
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="Sign-in is unavailable",
    )


def accepted_audiences(request: Request) -> frozenset[str]:
    """What THIS route's surface accepts. Unstated is nothing, never "staff".

    A route a web facet mounted is named `web:<facet>:...`; every other route
    is the API surface. A web page outside a facet accepts nobody."""
    scope = getattr(request, "scope", {})
    state = getattr(scope.get("app"), "state", None)
    name = getattr(scope.get("route"), "name", "") or ""
    if name.startswith("web:"):
        facets = getattr(state, FACET_AUDIENCES_ATTR, None) or {}
        return frozenset(facets.get(name.split(":")[1], ()))
    return frozenset(getattr(state, API_AUDIENCES_ATTR, None) or ())


def _ask(
    request: Request, source: PersonSource, *, surface: str
) -> tuple[str, Any, BaseException | None]:
    try:
        answer = source.identify(
            request,
            tenant=request.state.tenant,
            surface=surface,
            audiences=accepted_audiences(request),
        )
    except Exception as exc:
        return surface, None, exc
    return surface, answer, None


def ask_before_session(request: Request) -> Any:
    """Ask the source before the module's session takes a connection.

    The answer (or the failure) is kept for this request only, and judged by
    `identify_person` when a guard asks. Returned as given: never a permission."""
    source = person_source(request)
    if source is None or getattr(request.state, "tenant", None) is None:
        return None
    name = str(getattr(request.scope.get("route"), "name", "") or "")
    if name.startswith("web:"):
        surface = "web"
    elif request.headers.get("authorization", "").lower().startswith("bearer "):
        surface = "api"
    else:
        return None
    if getattr(request.state, _ANSWER_ATTR, None) is None:
        setattr(request.state, _ANSWER_ATTR, _ask(request, source, surface=surface))
    return getattr(request.state, _ANSWER_ATTR)[1]


def known_signed_out(request: Request) -> bool:
    """The source was asked and said nobody. Not asked, or failed, is not that."""
    _, person, failure = getattr(request.state, _ANSWER_ATTR, None) or ("", 0, None)
    return person is None and failure is None


def identify_person(
    request: Request, source: PersonSource, *, surface: str
) -> SignedInPerson | None:
    """Ask the bound source, and apply every port rule to its answer.

    Returns None only for "nobody is signed in". An error or a wrong kind of
    answer is 503; a person of another tenant, of an audience this surface does
    not accept, or a read-only person on a changing method is 403.
    """

    tenant = getattr(request.state, "tenant", None)
    if tenant is None:
        return None
    asked = getattr(request.state, _ANSWER_ATTR, None)
    if asked is None or asked[0] != surface:
        asked = _ask(request, source, surface=surface)
    _, person, failure = asked
    if failure is not None:
        raise _unavailable(failure, "failed") from None
    if person is None:
        return None
    if not isinstance(person, SignedInPerson):
        raise _unavailable(None, "failed")
    web_page = surface == "web" and not str(
        getattr(request.scope.get("route"), "name", "")
    ).startswith("web:")
    if web_page or person.audience not in accepted_audiences(request):
        # A customer's sign-in never opens a staff route.
        logger.warning("person refused: this surface does not accept the audience")
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Forbidden")
    if person.tenant_id != tenant.id:
        logger.warning("person source answered with a person of another tenant")
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Forbidden")
    if person.on_behalf_of is not None and not person.read_only:
        # Audit names one person only, so acting for another is refused.
        logger.warning("person refused: acting for another person must be read-only")
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Forbidden")
    if person.read_only and request.method not in READ_METHODS:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Forbidden")
    return person


def sign_in_url(request: Request, source: PersonSource) -> str:
    try:
        url = source.sign_in_url(request, audiences=accepted_audiences(request))
    except Exception as exc:
        raise _unavailable(exc, "sign_in_url failed") from None
    if not isinstance(url, str) or not url:
        raise _unavailable(None, "sign_in_url failed")
    return url


__all__ = [
    "API_AUDIENCES_ATTR",
    "FACET_AUDIENCES_ATTR",
    "HEADER_AUTHENTICATED_ATTR",
    "PersonSource",
    "READ_METHODS",
    "SIGNED_IN_GUARD_ATTR",
    "SignedInPerson",
    "ask_before_session",
    "identify_person",
    "person_source",
    "sign_in_url",
]
