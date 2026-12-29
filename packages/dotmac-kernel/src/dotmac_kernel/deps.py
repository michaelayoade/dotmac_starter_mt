"""Shared route dependencies."""

from __future__ import annotations

from collections.abc import Callable, Generator, Iterable, Sequence
from uuid import UUID

from fastapi import Depends, Header, HTTPException, Request, status
from fastapi.requests import HTTPConnection
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_kernel import access_holds, role_rights, second_factor, sessions
from dotmac_kernel.audit_record import set_audit_person
from dotmac_kernel.capabilities import CAPABILITY_CODE_ATTR, active_capabilities
from dotmac_kernel.entitlements import EntitlementDecision, is_entitled
from dotmac_kernel.exceptions import UnauthorizedError
from dotmac_kernel.machine_auth import (
    API_KEY_HEADER,
    CONNECTION_KEY_APPLICATION,
    MachineKeyUnavailableError,
    authenticate_machine,
)
from dotmac_kernel.machine_models import MachineCredential
from dotmac_kernel.models import (
    Party,
    PartyRoleGrant,
    PartyType,
    Role,
    Tenant,
)
from dotmac_kernel.permissions import (
    PERMISSION_CODE_ATTR,
    SUPER_ROLE,
    active_permissions,
)
from dotmac_kernel.request_sessions import (
    serve_platform_request_session,
    serve_request_session,
)
from dotmac_kernel.security import decode_access_token
from dotmac_kernel.session_runtime import resolve_database_runtime
from dotmac_kernel.signed_in import (
    HEADER_AUTHENTICATED_ATTR,
    READ_METHODS,
    SIGNED_IN_GUARD_ATTR,
    SignedInPerson,
    accepted_audiences,
    ask_before_session,
    identify_person,
    person_source,
)
from dotmac_kernel.web_surfaces import STAFF


def get_db(request: Request) -> Generator[Session, None, None]:
    """Thin FastAPI adapter over the database transaction owner.

    Resolves the runtime through `resolve_database_runtime` rather than
    importing `dotmac_kernel.db` directly — a product that sealed its own
    `DatabaseRuntime` binding (`ProductAssemblySpec.database_runtime`) is
    served here unchanged; the reference assembly, which binds none, still
    reaches its own instance through the same call. Route manifests are
    imported to discover and register modules before an assembly has
    resolved deployment configuration, so importing `dotmac_kernel.db`
    eagerly here — even indirectly, through the fallback inside
    `resolve_database_runtime` — would make package discovery require
    `DATABASE_URL`; that fallback import is itself deferred to call time for
    the same reason.
    """
    runtime = resolve_database_runtime()
    ask_before_session(request)
    tenant = getattr(request.state, "tenant", None)
    yield from serve_request_session(
        request, runtime, None if tenant is None else tenant.id
    )


def get_platform_db(
    connection: HTTPConnection = None,  # type: ignore[assignment]
) -> Generator[Session, None, None]:
    """Thin FastAPI adapter over the platform database transaction owner."""
    yield from serve_platform_request_session(connection, resolve_database_runtime())


def require_tenant(request: Request) -> Tenant:
    """For routes that operate on a tenant-scoped resource."""
    tenant = getattr(request.state, "tenant", None)
    if tenant is None:
        raise HTTPException(status_code=404, detail="Tenant not found")
    return tenant


def _open_to_suspended(request: Request) -> bool:
    """Whether the route says this one press stays open under a suspension. A
    route that says nothing is shut."""
    route = request.scope.get("route")
    asks = getattr(getattr(route, "endpoint", None), "way_in", None)
    return asks is not None and bool(asks(request.scope.get("path_params", {})))


def authenticate_request(request: Request, db: Session, *, token: str) -> Party | None:
    """The ONE token+session+party validation path — SoT for both the bearer
    (API) and cookie (web) auth flows.

    Returns the authenticated `Party`, or `None` on any failure. It raises only
    for a person on leave asking to change something (403). Callers decide how a
    `None` becomes a response: `require_user_auth` (below) turns it into a 401
    `HTTPException`; `dotmac_kernel.web_deps.require_web_auth` turns it into a
    `WebAuthRedirect` 302. This function does NOT resolve/require a tenant
    itself — it reads whatever `request.state.tenant` already holds (set by
    `TenantResolverMiddleware` before the route ever runs); if that's `None`
    it fails closed rather than raising, since a 404-vs-401-vs-redirect
    choice belongs to the caller, not this shared seam.

    Only `party_type == PartyType.person` parties can authenticate —
    organization parties have no credentials and can never be the `sub` of a
    session token, but the check is defense-in-depth against a stray/garbled
    token claiming an org party's id.
    """
    # With an app's own sign-in bound there is no second way in: every kernel
    # cookie and token is refused.
    if person_source(request) is not None:
        return None

    tenant = getattr(request.state, "tenant", None)
    if tenant is None:
        return None

    payload = decode_access_token(token)
    if payload is None or payload.get("tenant_id") != str(tenant.id):
        return None

    try:
        party_id = UUID(str(payload["sub"]))
    except (KeyError, ValueError):
        return None

    session = sessions.find(db, tenant_id=tenant.id, token=token)
    if session is None:
        return None
    if session.party_id != party_id or session.tenant_id != tenant.id:
        return None

    party = db.get(Party, party_id)
    if party is None or party.party_type != PartyType.person:
        return None
    # A deactivated party (leaver, suspension) fails on the very next request
    # even though its session row is unrevoked: `Party.is_active` is read on
    # every request, never cached, so deactivation does not depend on the
    # session cohort having been revoked as well. Same `None` as every other
    # failure — the caller cannot tell why.
    if not party.is_active:
        return None
    hold = access_holds.current(db, tenant.id, party_id)
    if hold is not None and not hold.read_only:
        return None
    # A session that did not prove the second step is no session for a person who
    # needs it now, however it was made: they sign in again.
    if (
        session.second_step_at is None
        and not session.second_step_device
        and second_factor.composed(request)
        and second_factor.required(db, tenant_id=tenant.id, party_id=party_id)
    ):
        return None
    if (
        hold is not None
        and request.scope.get("method", "GET") not in READ_METHODS
        and not (hold.own_only and _open_to_suspended(request))
    ):
        # On leave: signed in, and nothing is changed. The one refusal raised
        # here, because a redirect to sign in would not help them.
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Forbidden")
    sessions.touch(db, session)
    return party


def require_user_auth(
    request: Request,
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> Party:
    """Validate JWT/session (bearer header) and return the tenant-local party.

    Thin wrapper around `authenticate_request` (the shared validation seam)
    — behavior/signature unchanged from before the Task 3 refactor: same
    404 (missing tenant, via `require_tenant`) then 401 (everything else)
    ordering, proven by the existing auth unit+integration tests passing
    unmodified.
    """
    require_tenant(request)
    key = request.headers.get(API_KEY_HEADER)
    if key and _asks_a_right(request):
        return _person_of_key(request, db, key)  # type: ignore[return-value]
    token = _bearer_token(authorization)
    from dotmac_kernel.portal_switch import refuse_shut

    refuse_shut(request, db, accepted_audiences(request))
    source = person_source(request)
    if source is not None:
        # API routes carry no form token and answer scripts, so every call must
        # present a header the browser cannot send by itself.
        person = (
            None if token is None else identify_person(request, source, surface="api")
        )
        if person is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED, detail="Unauthorized"
            )
        refuse_shut(request, db, (person.audience or STAFF,))
        set_audit_person(
            db,
            person_id=person.id,
            name=person.display_name,
            tenant_id=person.tenant_id,
            signed_in=person,
        )
        return person  # type: ignore[return-value]  # the guards read the same
    if token is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Unauthorized"
        )
    party = authenticate_request(request, db, token=token)
    if party is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Unauthorized"
        )
    # Who changes a recorded table in this request.
    set_audit_person(
        db,
        person_id=party.id,
        name=party.display_name,
        tenant_id=party.tenant_id,
        party_id=party.id,
        signed_in=party,
    )
    return party


def _asks_a_right(request: Request) -> bool:
    """Does the route being served declare a permission? An API key is read
    nowhere else."""
    pending = [getattr(request.scope.get("route"), "dependant", None)]
    while pending:
        dependant = pending.pop()
        if dependant is None:
            continue
        if getattr(dependant.call, PERMISSION_CODE_ATTR, None):
            return True
        pending.extend(dependant.dependencies)
    return False


def _person_of_key(request: Request, db: Session, raw_key: str) -> SignedInPerson:
    """An API key somebody made, as the person the route's guards see: only the
    key's rights, and never more than its maker holds now. A sensitive right is
    never among them, because a key passes no second step."""
    tenant = require_tenant(request)
    refused = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED, detail="Unauthorized"
    )
    try:
        principal = authenticate_machine(db, raw_key)
    except (UnauthorizedError, MachineKeyUnavailableError):
        raise refused from None
    credential = db.get(MachineCredential, principal.credential_id)
    if credential and credential.source_application == CONNECTION_KEY_APPLICATION:
        raise refused  # it may outlive its maker: a machine road only
    made_by = credential.made_by_party_id if credential else None
    maker = db.get(Party, made_by) if made_by else None
    # A key no person made has nobody to bound it: it opens no route here.
    if (
        maker is None
        or maker.tenant_id != tenant.id
        or principal.tenant_id != tenant.id
    ):
        raise refused
    hold = access_holds.current(db, tenant.id, maker.id)
    if hold is not None and (
        not hold.read_only or hold.own_only or request.method not in READ_METHODS
    ):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Forbidden")
    catalogue = active_permissions()
    rights = frozenset(
        code
        for code in principal.scopes
        if (spec := catalogue.spec(code)) is not None
        and not spec.sensitive
        and authorize_party(db, tenant=tenant, party=maker, code=code)
    )
    person = SignedInPerson(
        id=maker.id,
        tenant_id=tenant.id,
        display_name=f"{maker.display_name} (API key {principal.label})"[:200],
        email=None,
        audience=STAFF,
        permissions=rights,
        session_ref=f"api-key:{principal.credential_id}",
    )
    request.state.machine_principal = principal
    request.state.source_application = principal.application
    set_audit_person(
        db,
        person_id=maker.id,
        name=person.display_name,
        tenant_id=tenant.id,
        party_id=maker.id,
        signed_in=person,
    )
    return person


def _holds_any_role(
    db: Session, *, tenant: Tenant, party: Party, role_slugs: Sequence[str]
) -> bool:
    """The ONE role-membership query — shared by `require_role` (one slug) and
    nothing else: a RIGHT is answered by `role_rights`. One
    implementation on purpose: a fix to the tenant scoping or the join lands
    once and both guards get it, exactly as `authenticate_request` is the one
    token/session seam behind both the bearer and cookie flows.

    An INACTIVE party holds no role here, whatever grant rows it still has:
    `Party.is_active` is joined and required, as defence in depth for
    `authorize_party` calls made outside a route (jobs, services) where
    `authenticate_request` never ran."""
    if isinstance(party, SignedInPerson):
        # An app's own person holds no kernel role: fail closed.
        return False
    if role_rights.reads_own_only(db, tenant.id, party.id):
        return False
    return (
        db.scalars(
            select(PartyRoleGrant)
            .join(
                Role,
                (Role.id == PartyRoleGrant.role_id)
                & (Role.tenant_id == PartyRoleGrant.tenant_id),
            )
            .join(
                Party,
                (Party.id == PartyRoleGrant.party_id)
                & (Party.tenant_id == PartyRoleGrant.tenant_id),
            )
            .where(PartyRoleGrant.tenant_id == tenant.id)
            .where(PartyRoleGrant.party_id == party.id)
            .where(Party.tenant_id == tenant.id)
            .where(Party.is_active.is_(True))
            .where(Role.tenant_id == tenant.id)
            .where(Role.slug.in_(tuple(role_slugs)))
        ).first()
        is not None
    )


def authorize_party(
    db: Session, *, tenant: Tenant, party: Party | SignedInPerson, code: str
) -> bool:
    """The ONE permission decision — SoT for every surface, however the party
    was authenticated.

    Exactly the relationship `authenticate_request` has to the bearer and cookie
    auth flows, one layer up: that seam answers "who is this?" without caring
    which transport carried the credential, and this one answers "may they?"
    without caring how they were identified. A bearer route, a cookie-rendered
    admin page and a separate assembly's portal reach the SAME arithmetic, so a
    fix to the tenant scoping, the join, or the answer (`role_rights`) lands
    once.

    Authentication-neutral means the caller has ALREADY proved the party. This
    function never reads a header, a cookie or a session; it takes an
    established `(tenant, party)` and a declared `code`, and returns a bool.
    It raises `UndeclaredPermissionError` for a code no installed module
    declares — fail closed, never fail open (see `dotmac_kernel.permissions`).

    Prefer `permission_guard` on a route: it wraps this with the boot-time
    declaration check that makes a typo'd code stop the boot rather than
    surface as a mystery 403. Call this directly only where a decision is
    needed OUTSIDE a route dependency — inside a service, or a template's
    optional slot.
    """
    return code in authorized_codes(db, tenant=tenant, party=party, codes=(code,))


def authorized_codes(
    db: Session,
    *,
    tenant: Tenant,
    party: Party | SignedInPerson,
    codes: Iterable[str],
) -> frozenset[str]:
    """Of ``codes``, those this party holds: ``authorize_party``'s decision for
    many, with the person's rights read once. Every code must be declared."""
    catalogue = active_permissions()
    specs = {code: catalogue.require(code) for code in codes}
    if not specs or party.tenant_id != tenant.id:
        return frozenset()
    if not isinstance(party, SignedInPerson):
        held = role_rights.held_codes(db, tenant.id, party.id)
        return frozenset(specs) & held
    # A key's rights open nothing sensitive, whatever opens what.
    a_key = (party.session_ref or "").startswith("api-key:")

    def may(code: str) -> bool:
        sensitive = specs[code].sensitive
        if sensitive and a_key:
            return False
        # A right that opens this one gives it, as it does for a role.
        openers = catalogue.openers(code)
        if code in party.permissions or any(o in party.permissions for o in openers):
            return True
        # A sensitive permission is never picked up by "everything".
        return party.all_permissions and not sensitive

    return frozenset(code for code in specs if may(code))


def require_role(role_slug: str):
    """Return a dependency that requires the current party to hold `role_slug`.

    The RAW role check. Prefer `require_permission` for a new route: it names
    the authorization DECISION (a declared, owned permission code) rather than
    one role slug that happens to satisfy it today.
    """

    def _dependency(
        request: Request,
        party: Party = Depends(require_user_auth),
        db: Session = Depends(get_db),
    ) -> Party:
        tenant = require_tenant(request)
        # A role asked for by name stands for rights the Super administrator has.
        if not _holds_any_role(
            db, tenant=tenant, party=party, role_slugs=(role_slug, SUPER_ROLE)
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN, detail="Forbidden"
            )
        return party

    return _dependency


def _forbidden(request: Request) -> Exception:
    """The API plane's refusal: the same 403 `require_role` gives."""
    return HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Forbidden")


def permission_guard(
    code: str,
    *,
    authenticated_party: Callable[..., Party],
    denied: Callable[[Request], Exception] = _forbidden,
):
    """Return a route dependency enforcing `code`, over ANY authentication.

    The authentication-neutral half of `require_permission`. Two parameters are
    what a surface supplies, and they are the only two things the surfaces
    actually disagree about:

    - `authenticated_party` — a dependency that proves the actor and returns a
      `Party`. Bearer routes pass `require_user_auth`; a cookie surface passes
      its own guard, which reads ITS OWN cookie and calls
      `authenticate_request`. The kernel never learns the cookie's name.
    - `denied` — builds the refusal from the request. It answers the
      AUTHORIZATION question, so it is a permission-denied response (403) on
      every surface, including a rendered portal.

      **A denial must not redirect to login.** By the time `denied` is called
      the actor is already authenticated: `authenticated_party` succeeded. A
      redirect to login tells a signed-in user to sign in, which they cannot
      usefully act on — best case a confusing bounce, worst case a loop as the
      login sees a valid session and sends them back. Unauthenticated is the
      OTHER seam's job: `authenticated_party` raises its own redirect
      (`web_deps.WebAuthRedirect`) before authorization is ever consulted. Keep
      the two answers distinct — "who are you?" redirects, "may you?" refuses.
      A portal that wants a branded 403 renders one; that is still a refusal.

    Everything else — the declaration lookup, the code→roles binding and the
    membership query — is `authorize_party`, shared verbatim.

    **Why a factory rather than a documented recipe.** An assembly with its own
    session cookie (ADR-0021's third plane) must not re-implement the role query
    to get an authorization check; that is how a plane falls behind a kernel
    security fix. It must also not lose the boot-time declaration check, which
    is the whole reason a typo'd code is a startup failure instead of a mystery
    403. This factory hands over both: the stamp below is what `create_app`
    reads back off every mounted route, so a guard built here is validated at
    boot exactly like a first-party one.
    """

    def _dependency(
        request: Request,
        party: Party = Depends(authenticated_party),
        db: Session = Depends(get_db),
    ) -> Party:
        tenant = require_tenant(request)
        if not authorize_party(db, tenant=tenant, party=party, code=code):
            raise denied(request)
        return party

    setattr(_dependency, PERMISSION_CODE_ATTR, code)
    return _dependency


def require_permission(code: str):
    """Return a BEARER dependency requiring the declared permission `code`
    (module control-plane directive step 3).

    The declaration-driven guard, layered over `require_role`'s role check:
    `code` must be declared by an installed module's manifest
    (`permissions=(PermissionSpec(...),)`), and the actor satisfies it by
    holding a role that has that right (`role_rights`). The route therefore
    names the DECISION, and the company's roles — not the call site — decide
    who satisfies it.

    Two independent failure modes, deliberately at different times:

    - **Undeclared code → boot failure.** The returned dependency is stamped
      with `code` (`PERMISSION_CODE_ATTR`), and `create_app` walks every mounted
      route and validates each stamped code against the catalogue. A typo stops
      the boot, not the first request that reaches the route.
    - **Actor lacks the permission → 403** at request time, the same response
      `require_role` gives, so migrating a route from one to the other changes
      no observable behavior while the roles hold the same.

    A code that is somehow undeclared at request time (no catalogue installed —
    see `dotmac_kernel.permissions`) raises `UndeclaredPermissionError` rather
    than allowing the request: fail closed, never fail open.

    This is now `permission_guard` bound to the bearer flow, and holds no
    decision of its own — see that factory for a cookie-authenticated surface.
    """
    return permission_guard(code, authenticated_party=require_user_auth)


def require_capability(code: str):
    """Return a dependency that requires the TENANT to be entitled to `code`
    (module control-plane directive step 4).

    **A different question from `require_permission`, and the two compose.**
    A permission asks "may this ACTOR do it?"; a capability asks "does this
    TENANT have the feature at all?". An admin of a tenant that never bought
    custom fields holds every relevant permission and is still not entitled, and
    a viewer in a tenant that did buy them is entitled and still not permitted.
    Collapsing them would make one decision answer for both, which is how a
    plan-name check ends up hardcoded inside a route.

    The decision is LOCAL and explainable: `is_entitled` is a pure read of the
    tenant's grant store (`dotmac_kernel.entitlements`). A request-time check
    never calls a payment provider and never validates a licence over the
    network — ADR-0003 is explicit about that, and it is why the signed-licence
    receiver PROJECTS into grants rather than being consulted per request.

    Two failure modes, deliberately at different times, mirroring
    `require_permission`:

    - **Undeclared code → boot failure.** The returned dependency is stamped
      with `code` (`CAPABILITY_CODE_ATTR`) and `create_app` validates every
      mounted route's stamped codes against the installed catalogue. A typo
      stops the boot rather than silently denying every request to that route
      forever — which would read as an entitlement bug, not a declaration one.
    - **Tenant not entitled → 403** at request time, carrying the decision's
      stable `reason` code (`not_granted` / `revoked`) so an operator can tell
      "never had it" from "had it and lost it" without reading the database.

    Deny-by-default: no grant row means not entitled. A capability whose
    catalogue was never installed raises `UndeclaredCapabilityError` rather than
    allowing the request — fail closed, never fail open.
    """

    def _dependency(
        request: Request,
        db: Session = Depends(get_db),
    ) -> EntitlementDecision:
        tenant = require_tenant(request)
        active_capabilities().require(code)
        decision = is_entitled(db, tenant_id=tenant.id, capability_code=code)
        if not decision.allowed:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                # The reason is a stable, language-neutral code — never a
                # payment or licence status, which a request-time check does
                # not know and must not imply.
                detail={
                    "error": "not_entitled",
                    "capability": code,
                    "reason": decision.reason,
                },
            )
        # Returned, not discarded: a route that needs the grant's `limits` (a
        # seat count, a quota) reads them from the same decision that admitted
        # it, rather than issuing a second, possibly-disagreeing read.
        return decision

    setattr(_dependency, CAPABILITY_CODE_ATTR, code)
    return _dependency


def idempotency_key(
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> str | None:
    """The client-supplied `Idempotency-Key` header, or None when absent.

    Optional by design: the kernel takes no position on which routes require a
    key — that is the product's decision, expressed by raising when this returns
    None. What the kernel DOES own is the header's spelling and its length
    limit, so every Dotmac API answers the same way and a key too long for the
    ledger is a 400 at the seam rather than a database error mid-flush.

    Pass the result to a service that wraps its work in
    `dotmac_kernel.idempotency.execute_once`. Routes stay thin (ADR-0010): the
    dependency reads a header, it does not decide anything.
    """
    # Local for the same reason as the DB adapters above: the idempotency owner
    # imports `conflict_savepoint`, which imports the eager engine. Reading a
    # header must not make every package importing route guards require a DSN.
    from dotmac_kernel.idempotency import MAX_KEY_LENGTH

    if idempotency_key is None:
        return None
    trimmed = idempotency_key.strip()
    if not trimmed:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Idempotency-Key must not be blank",
        )
    if len(trimmed) > MAX_KEY_LENGTH:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=("Idempotency-Key must be at most " f"{MAX_KEY_LENGTH} characters"),
        )
    return trimmed


setattr(require_user_auth, HEADER_AUTHENTICATED_ATTR, True)
setattr(require_user_auth, SIGNED_IN_GUARD_ATTR, True)


def _bearer_token(authorization: str | None) -> str | None:
    if not authorization:
        return None
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token:
        return None
    return token


__all__ = [
    "Depends",
    "authenticate_request",
    "authorize_party",
    "authorized_codes",
    "get_db",
    "get_platform_db",
    "idempotency_key",
    "permission_guard",
    "require_capability",
    "require_permission",
    "require_role",
    "require_tenant",
    "require_user_auth",
]
