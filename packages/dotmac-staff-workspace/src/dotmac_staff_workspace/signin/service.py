"""Staff sign-in and sign-out over the kernel's session, password and identity owners.

The only sign-in owner (registration and `/me` are in `accounts`). This module
owns no table: it reads `Party` and
`UserCredential` and writes `AuthSession` through the kernel's public models and
identity storage, inside the caller's transaction.

Kept from the reference, on purpose:
- same work for an unknown e-mail, an organisation party, a person without a
  credential, an inactive person and a wrong password: exactly one real
  the kernel credential lifecycle owner (a dummy hash when there is none),
  then the same `None`;
- the party row is locked (`FOR UPDATE`) before the credential is read, so a
  concurrent deactivation that committed first is seen and no session is issued;
- a verified legacy or out-of-date hash is rewritten as current Argon2id;
- only the hash of the session token is stored (`AuthSession.token_hash`).

Added: input length caps. A field longer than the cap is treated like an unknown
account (one dummy verification, same `None`), so a huge body cannot be used to
make the server hash megabytes.
"""

from __future__ import annotations

import hmac
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from sys import exc_info
from typing import NoReturn, cast
from uuid import UUID

from dotmac_kernel import (
    access_holds,
    account_notices,
    one_time_links,
    second_factor,
    sessions,
    staff_sign_in,
)
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.credential_lifecycle import (
    CredentialLifecycle,
    CredentialSnapshot,
    CredentialSubjectRef,
)
from dotmac_kernel.delivery_dispatch import require_secret_key
from dotmac_kernel.deps import authorize_party
from dotmac_kernel.exceptions import UnauthorizedError
from dotmac_kernel.identity import normalize_email
from dotmac_kernel.identity_admin import (
    IdentityAdminRefusal,
    lock_parties,
    revoke_party_sessions,
)
from dotmac_kernel.models import (
    AuthSession,
    OneTimeLink,
    Party,
    PartyType,
    SecondStepTicket,
    Tenant,
    UserCredential,
)
from dotmac_kernel.security import hash_password, hash_token
from dotmac_kernel.transactions import (
    ConflictSavepointPhase,
    ConflictSavepointProtocolError,
    conflict_savepoint,
    current_conflict_savepoint,
)
from sqlalchemy import Table, event, func, insert, select, update
from sqlalchemy.engine import Connection, NestedTransaction, RootTransaction
from sqlalchemy.orm import Session, SessionTransaction

from dotmac_staff_workspace.signin import account_links

# Password decisions belong to the kernel's credential lifecycle owner: one
# verification, a dummy check for an unknown person (so no failure is cheaper
# than another: no timing oracle), and a requested hash upgrade.
_APPLICATION = "staff_auth"
_PRINCIPAL_KIND = "staff_person"
_UNKNOWN = CredentialSubjectRef(_APPLICATION, _PRINCIPAL_KIND, "unknown", "unknown")


class _UnsupportedPort(RuntimeError):
    pass


def _unsupported(name: str) -> _UnsupportedPort:
    return _UnsupportedPort(f"staff sign-in does not support {name}")


class _Sessions:
    def request_revocation(self, *args: object, **kwargs: object) -> None:
        raise _unsupported("request_revocation")


class _Recovery:
    def emit(self, *args: object, **kwargs: object) -> None:
        raise _unsupported("emit")

    def consume(self, *args: object, **kwargs: object) -> bool:
        raise _unsupported("consume")


class _Audit:
    def record_event(self, *args: object, **kwargs: object) -> None:
        raise _unsupported("record_event")

    def record_receipt(self, *args: object, **kwargs: object) -> None:
        raise _unsupported("record_receipt")

    def find_receipt(self, *args: object, **kwargs: object) -> None:
        raise _unsupported("find_receipt")


class _Store:
    """Hands the lifecycle owner the one credential this attempt already read.

    The table has no credential version, so it reports 0; the recheck under the
    person's lock compares the hash itself. Every write method is absent.
    """

    def __init__(self, found: _Found | None) -> None:
        self._found = found

    def load(self, subject: CredentialSubjectRef) -> CredentialSnapshot | None:
        found = self._found
        if found is None or found.password_hash is None:
            return None
        return CredentialSnapshot(
            subject=subject,
            password_hash=found.password_hash,
            credential_version=0,
            is_active=found.is_active,
        )

    def lock_for_update(self, *args: object, **kwargs: object) -> None:
        raise _unsupported("lock_for_update")

    def create(self, *args: object, **kwargs: object) -> None:
        raise _unsupported("create")

    def write_hash(self, *args: object, **kwargs: object) -> None:
        raise _unsupported("write_hash")


def _lifecycle(found: _Found | None) -> CredentialLifecycle:
    return CredentialLifecycle(
        store=_Store(found),  # type: ignore[arg-type]
        sessions=_Sessions(),
        recovery=_Recovery(),
        audit=_Audit(),
    )


# The kernel builds its dummy hash on first use: do that now, so the first
# unknown account does not take longer than the rest and is not recognisable.
_lifecycle(None).verify(_UNKNOWN, "x")

MAX_EMAIL_LENGTH = 320
MAX_PASSWORD_LENGTH = 1024
#: A password chosen through a link: the registration API's own bounds.
NEW_PASSWORD_LENGTHS = (8, 256)

SUCCESS_ACTION = "staff_auth.signin.success"
FAILURE_ACTION = "staff_auth.signin.failure"
SIGNOUT_ACTION = "staff_auth.signout"
# Actor recorded for an attempt that proved no identity.
_ANONYMOUS_ACTOR = "staff_auth.anonymous"


@dataclass(frozen=True, slots=True)
class _Found:
    party_id: UUID
    is_active: bool
    password_hash: str | None


class _NotAdmitted(UnauthorizedError):
    """Verified, active, but not admitted to the staff facet."""


class _Suspended(UnauthorizedError):
    """Verified, but a suspension applies."""


@dataclass(frozen=True, slots=True)
class SecondStep:
    """The password was right and no session was made: a code is needed."""

    party_id: UUID
    enrolled: bool
    #: The outside link it began with, when a provider proved them.
    binding_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class Evidence:
    """Where an attempt came from, stored as data and never interpreted."""

    client_address: str | None = None
    user_agent: str | None = None


def _may_enter(
    db: Session,
    tenant: Tenant,
    party: Party,
    admission_permission: str | None,
) -> None:
    """Recheck under the person's lock: not suspended, and admitted."""
    hold = access_holds.current(db, tenant.id, party.id)
    if hold is not None and not hold.read_only:
        raise _Suspended("Invalid credentials")
    if admission_permission is not None and not authorize_party(
        db, tenant=tenant, party=party, code=admission_permission
    ):
        raise _NotAdmitted("Invalid credentials")


def _insert_session(
    db: Session,
    tenant: Tenant,
    party_id: UUID,
    evidence: Evidence,
    *,
    second_step_at: datetime | None = None,
    second_step_device: bool | None = None,
    binding_id: UUID | None = None,
) -> str:
    token, values = sessions.new_session(
        db,
        tenant_id=tenant.id,
        party_id=party_id,
        ip=evidence.client_address,
        user_agent=evidence.user_agent,
        second_step_at=second_step_at,
        second_step_device=second_step_device,
        began=staff_sign_in.OUTSIDE if binding_id else staff_sign_in.PASSWORD,
        external_identity_binding_id=binding_id,
    )
    db.execute(insert(cast(Table, AuthSession.__table__)).values(**values))
    return token


def _clean(value: str, maximum: int) -> bool:
    """False for anything that must get the generic refusal without a database
    round trip: too long, a NUL, or text that cannot be encoded as UTF-8."""
    if len(value) > maximum or "\x00" in value:
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _find(db: Session, tenant: Tenant, email: str) -> _Found | None:
    """Read-only, takes no lock. Admission is NOT looked at here: a known and an
    unknown account must cost the same until the password has been verified."""
    row = db.execute(
        select(Party.id, Party.is_active, UserCredential.password_hash)
        .outerjoin(
            UserCredential,
            (UserCredential.tenant_id == Party.tenant_id)
            & (UserCredential.party_id == Party.id),
        )
        .where(Party.tenant_id == tenant.id)
        .where(Party.party_type == PartyType.person)
        # Must stay `func.lower(Party.email)`: the unique index is built on it.
        .where(func.lower(Party.email) == email)
        .execution_options(populate_existing=True)
    ).first()
    if row is None:
        return None
    party_id, is_active, password_hash = row
    return _Found(party_id, bool(is_active), password_hash)


def _issue_session(
    db: Session,
    tenant: Tenant,
    found: _Found,
    verified_hash: str,
    upgraded_hash: str | None,
    admission_permission: str | None,
    old_party_id: UUID | None = None,
    device: str | None = None,
    evidence: Evidence | None = None,
) -> str | SecondStep:
    """Under the person's row lock: recheck, then issue, or say that the second
    step is needed. No hashing in here."""
    with _operation(db) as owner:
        tid = tenant.id
        owner.check()
        # Both people (the one signing in and the owner of the browser's old
        # session) are locked together in ID order, so two browsers swapping
        # users cannot lock them in opposite orders and deadlock.
        ids = tuple(sorted({found.party_id, *([old_party_id] if old_party_id else [])}))
        try:
            lock_parties(db, tenant_id=tid, party_ids=ids)
        except IdentityAdminRefusal as exc:
            raise UnauthorizedError("Invalid credentials") from exc
        owner.check()
        party = db.scalars(
            select(Party)
            .where(Party.tenant_id == tid, Party.id == found.party_id)
            .execution_options(populate_existing=True)
        ).first()
        credential = (
            db.scalars(
                select(UserCredential)
                .where(
                    UserCredential.tenant_id == tid,
                    UserCredential.party_id == found.party_id,
                )
                .execution_options(populate_existing=True)
            ).first()
            if party is not None
            else None
        )
        owner.check()
        if (
            party is None
            or credential is None
            or not party.is_active
            or not hmac.compare_digest(
                credential.password_hash.encode(), verified_hash.encode()
            )
        ):
            raise UnauthorizedError("Invalid credentials")
        _may_enter(db, tenant, party, admission_permission)
        owner.check()
        if upgraded_hash is not None:
            owner.track(credential, ("password_hash", "updated_at"))
            db.execute(
                update(cast(Table, UserCredential.__table__))
                .where(
                    UserCredential.tenant_id == tid,
                    UserCredential.id == credential.id,
                    UserCredential.party_id == credential.party_id,
                    UserCredential.password_hash == verified_hash,
                )
                .values(password_hash=upgraded_hash)
            )
            db.refresh(credential, attribute_names=["password_hash", "updated_at"])
            owner.check()
        pid = credential.party_id
        enrolled = second_factor.enrolled(db, tenant_id=tid, party_id=pid)
        remembered = None
        if enrolled or second_factor.required(db, tenant_id=tid, party_id=pid):
            remembered = enrolled and second_factor.device_remembered(
                db, tenant_id=tid, party_id=pid, value=device
            )
            if not remembered:
                return SecondStep(pid, enrolled)
        owner.check()
        return _insert_session(
            db, tenant, pid, evidence or Evidence(), second_step_device=remembered
        )


def _live_session_party(db: Session, tenant: Tenant, token: str | None) -> UUID | None:
    """Owner of the still-live session behind `token`, read without a lock."""
    if not token:
        return None
    return db.scalar(
        select(AuthSession.party_id).where(
            AuthSession.tenant_id == tenant.id,
            AuthSession.token_hash == hash_token(token),
            AuthSession.revoked_at.is_(None),
        )
    )


def _audit(
    db: Session,
    tenant: Tenant,
    action: str,
    *,
    party_id: UUID | None,
    success: bool,
    reason: str,
    client_address: str | None,
    user_agent: str | None,
) -> None:
    """One audit row inside the caller's transaction. Never the e-mail text,
    never a password or hash. A failure row is written by the normal request
    path, so it commits with the (normally returned) failed request."""
    details: dict[str, object] = {"reason": reason}
    if party_id is not None and not success:
        details["target_party_id"] = str(party_id)
    agent = "".join(ch for ch in (user_agent or "") if ch.isprintable())[:200]
    if success and party_id is not None:
        # A signed-in person is the actor.
        write_audit_event(
            db,
            tenant_id=tenant.id,
            actor_type="user",
            actor_id=str(party_id),
            actor_party_id=party_id,
            action=action,
            entity_type="staff_session",
            is_success=success,
            ip_address=(client_address or None),
            user_agent=agent or None,
            details=details,
        )
    else:
        # A failed attempt has no proven person: the anonymous service actor.
        write_audit_event(
            db,
            tenant_id=tenant.id,
            actor_type="service",
            actor_id=_ANONYMOUS_ACTOR,
            actor_party_id=None,
            action=action,
            entity_type="staff_session",
            is_success=success,
            ip_address=(client_address or None),
            user_agent=agent or None,
            details=details,
        )
    db.flush()


def _no_audit(*args: object, **kwargs: object) -> None:
    return None


def browser_stamp(db: Session, tenant: Tenant, username: str) -> str | None:
    """What a known-browser cookie is bound to: the person and their current
    credential (never shown or stored by the caller). `None` for an unknown
    person or one without a credential. A password change changes it, which
    revokes every known-browser cookie of that account."""
    if not _clean(username, MAX_EMAIL_LENGTH):
        return None
    found = _find(db, tenant, normalize_email(username))
    if found is None or found.password_hash is None:
        return None
    return f"{found.party_id}|{found.password_hash}"


def refuse_unchecked(
    db: Session,
    tenant: Tenant,
    *,
    client_address: str | None,
    user_agent: str | None,
) -> None:
    """The work of a refused attempt that was not checked at all, so a refusal by
    the account-wide limit costs what a wrong password costs: one verification
    and one audit row."""
    _lifecycle(None).verify(_UNKNOWN, "x")
    _audit(
        db,
        tenant,
        FAILURE_ACTION,
        party_id=None,
        success=False,
        reason="account_limited",
        client_address=client_address,
        user_agent=user_agent,
    )


def refuse_api_unchecked() -> NoReturn:
    """The API's refusal of an attempt that was not checked at all: the answer of
    a wrong password, at the cost of one verification. No audit row, as for every
    API sign-in."""
    _lifecycle(None).verify(_UNKNOWN, "x")
    raise UnauthorizedError("Invalid credentials")


def api_sign_in(
    db: Session,
    tenant: Tenant,
    username: str,
    password: str,
    *,
    code: str | None = None,
    client_address: str | None = None,
    user_agent: str | None = None,
) -> str | SecondStep | None:
    """A bearer token for any active person with a password, or the one generic
    refusal. No facet admission: what the token may do is decided per route.
    No audit row for the password (the staff browser sign-in writes them).

    A person who needs the second step sends the code with the password. `None`
    is a refused code: returned, not raised, so the count of wrong codes is kept.
    """
    result = _sign_in(
        db,
        tenant,
        username,
        password,
        admission_permission=None,
        audit=False,
        client_address=client_address,
        user_agent=user_agent,
    )
    if result is None:
        raise UnauthorizedError("Invalid credentials")
    if isinstance(result, str) or code is None or not result.enrolled:
        return result
    pid = result.party_id
    lock_parties(db, tenant_id=tenant.id, party_ids=(pid,))
    # A recovery code is for the browser, which enrols again at once.
    check = second_factor.check(
        db, tenant_id=tenant.id, party_id=pid, code=code, recovery=False
    )
    if check.result != "totp":
        _audit_step(db, tenant, pid, check.result, Evidence(client_address, user_agent))
        return None
    return _issue_proved(
        db,
        tenant,
        pid,
        None,
        Evidence(client_address, user_agent),
        second_step_at=datetime.now(UTC),
    )


def sign_in(
    db: Session,
    tenant: Tenant,
    username: str,
    password: str,
    *,
    admission_permission: str,
    previous_token: str | None = None,
    client_address: str | None = None,
    user_agent: str | None = None,
    device: str | None = None,
) -> str | SecondStep | None:
    """A staff browser sign-in: admission to the facet is required. `device` is
    the value of the remembered-device cookie, if the browser has one."""
    if not admission_permission:
        raise ValueError("a staff sign-in needs the facet's admission permission")
    return _sign_in(
        db,
        tenant,
        username,
        password,
        admission_permission=admission_permission,
        previous_token=previous_token,
        client_address=client_address,
        user_agent=user_agent,
        device=device,
    )


def _sign_in(
    db: Session,
    tenant: Tenant,
    username: str,
    password: str,
    *,
    admission_permission: str | None,
    previous_token: str | None = None,
    client_address: str | None = None,
    user_agent: str | None = None,
    audit: bool = True,
    device: str | None = None,
) -> str | SecondStep | None:
    """Return a new session token on success, `None` on any refusal.

    Order of work (the timing and lock rules):
    1. lookup and admission, no lock;
    2. exactly one password verification, no lock: against the person's hash, or
       the dummy hash for an unknown, credential-less or malformed attempt;
    3. only for a verified, active, admitted person: lock the row, recheck the
       status, the same hash and admission, issue the session. The upgraded
       hash (if any) is computed before the lock, so no hashing runs under it;
    4. end the browser's previous session, and write the audit row.
    A refusal never says why, to the browser; the audit row records a reason.
    """
    # The caller's unflushed work is refused before any read can flush it.
    _pending(db)
    record = _audit if audit else _no_audit
    if not (
        _clean(username, MAX_EMAIL_LENGTH) and _clean(password, MAX_PASSWORD_LENGTH)
    ):
        _lifecycle(None).verify(_UNKNOWN, "x")
        record(
            db,
            tenant,
            FAILURE_ACTION,
            party_id=None,
            success=False,
            reason="invalid_input",
            client_address=client_address,
            user_agent=user_agent,
        )
        return None
    found = _find(db, tenant, normalize_email(username))
    verified_hash = found.password_hash if found is not None else None
    subject = (
        CredentialSubjectRef(
            _APPLICATION, _PRINCIPAL_KIND, str(found.party_id), str(found.party_id)
        )
        if found is not None
        else _UNKNOWN
    )
    result = _lifecycle(found).verify(subject, password)
    reason = "bad_credentials"
    token: str | SecondStep | None = None
    if found is not None and verified_hash is not None:
        if result.verdict == "disabled":
            reason = "inactive"
        elif result.accepted:
            try:
                token = _issue_session(
                    db,
                    tenant,
                    found,
                    verified_hash,
                    result.replacement_hash,
                    admission_permission,
                    _live_session_party(db, tenant, previous_token),
                    device,
                    Evidence(client_address, user_agent),
                )
            except _Suspended:
                reason = "suspended"
            except _NotAdmitted:
                reason = "not_admitted"
            except UnauthorizedError:
                reason = "changed_during_sign_in"
    if token is None:
        record(
            db,
            tenant,
            FAILURE_ACTION,
            party_id=found.party_id if found is not None else None,
            success=False,
            reason=reason,
            client_address=client_address,
            user_agent=user_agent,
        )
        return None
    if isinstance(token, SecondStep):
        # No session yet, so nothing is signed out and nothing has succeeded.
        return token
    db.flush()
    replaced = bool(previous_token) and (
        _revoke(db, tenant, previous_token) is not None
    )
    record(
        db,
        tenant,
        SUCCESS_ACTION,
        party_id=found.party_id if found else None,
        success=True,
        reason="replaced_session" if replaced else "ok",
        client_address=client_address,
        user_agent=user_agent,
    )
    return token


def _revoke(db: Session, tenant: Tenant, token: str | None) -> UUID | None:
    """Revoke the `AuthSession` backing `token`, if any.

    Plain, direct query against `AuthSession` — a CORE model — same pattern
    `login()` above uses to CREATE a session; this is the mirror-image
    REVOKE. Silently no-ops on a missing/already-revoked/foreign token —
    logout must always succeed from the caller's point of view (clearing a
    stale cookie is not an error).
    """
    with _operation(db) as owner:
        if not token:
            return None
        tid = tenant.id
        owner.check()
        digest = hash_token(token)
        # Detached discovery is not authority, and takes no child lock.
        found = db.execute(
            select(AuthSession.id, AuthSession.party_id).where(
                AuthSession.tenant_id == tid,
                AuthSession.token_hash == digest,
                AuthSession.revoked_at.is_(None),
            )
        ).first()
        if found is None:
            return None
        sid, pid = found
        # The party lock, then the session lock: both taken by the kernel owner.
        try:
            lock_parties(db, tenant_id=tid, party_ids=(pid,))
        except IdentityAdminRefusal:
            # The person was deleted meanwhile: nothing left to end, and
            # signing out always succeeds.
            return None
        still = db.scalar(
            select(AuthSession.id).where(
                AuthSession.tenant_id == tid,
                AuthSession.party_id == pid,
                AuthSession.id == sid,
                AuthSession.token_hash == digest,
                AuthSession.revoked_at.is_(None),
            )
        )
        cohort = () if still is None else (still,)
        if not cohort:
            return None
        revoke_party_sessions(
            db,
            tenant_id=tid,
            party_id=pid,
            session_ids=cohort,
            revoked_at=datetime.now(UTC),
        )
        _refresh_sessions(db, cohort, owner=owner)
        return pid


def sign_out(
    db: Session,
    tenant: Tenant,
    token: str | None,
    *,
    client_address: str | None = None,
    user_agent: str | None = None,
) -> None:
    """End the session behind `token`; always succeeds. Audited only when a live
    session was really ended (no row for a stale or foreign cookie)."""
    party_id = _revoke(db, tenant, token)
    if party_id is not None:
        db.flush()
        _audit(
            db,
            tenant,
            SIGNOUT_ACTION,
            party_id=party_id,
            success=True,
            reason="ok",
            client_address=client_address,
            user_agent=user_agent,
        )


def _audit_step(
    db: Session, tenant: Tenant, party_id: UUID, result: str, evidence: Evidence
) -> None:
    _audit(
        db,
        tenant,
        FAILURE_ACTION,
        party_id=party_id,
        success=False,
        reason=f"second_step_{result}",
        client_address=evidence.client_address,
        user_agent=evidence.user_agent,
    )


def _step_event(db: Session, tenant: Tenant, party_id: UUID, action: str) -> None:
    write_audit_event(
        db,
        tenant_id=tenant.id,
        actor_type="user",
        actor_id=str(party_id),
        actor_party_id=party_id,
        action=action,
        entity_type="second_factor",
        entity_id=str(party_id),
    )
    db.flush()


def _issue_proved(
    db: Session,
    tenant: Tenant,
    party_id: UUID,
    admission_permission: str | None,
    evidence: Evidence,
    *,
    second_step_at: datetime,
    binding_id: UUID | None = None,
) -> str:
    """The session of a person who has just proved the second step, rechecked
    under their lock. The caller already holds the lock in this transaction."""
    db.flush()
    with _operation(db) as owner:
        owner.check()
        lock_parties(db, tenant_id=tenant.id, party_ids=(party_id,))
        party = db.scalars(
            select(Party)
            .where(Party.tenant_id == tenant.id, Party.id == party_id)
            .execution_options(populate_existing=True)
        ).first()
        if party is None or not party.is_active:
            raise UnauthorizedError("Invalid credentials")
        _may_enter(db, tenant, party, admission_permission)
        # the link or its connection may have been put off while the code waited
        if binding_id is not None and not staff_sign_in.usable_link(
            db, tenant.id, party_id, binding_id
        ):
            raise UnauthorizedError("Invalid credentials")
        owner.check()
        token = _insert_session(
            db,
            tenant,
            party_id,
            evidence,
            second_step_at=second_step_at,
            binding_id=binding_id,
        )
    _audit(
        db,
        tenant,
        SUCCESS_ACTION,
        party_id=party_id,
        success=True,
        reason="second_step",
        client_address=evidence.client_address,
        user_agent=evidence.user_agent,
    )
    return token


# ── The browser's second step ───────────────────────────────────────────────

_PENDING = (
    second_factor.Ticket.CODE,
    second_factor.Ticket.ENROL,
    second_factor.Ticket.REENROL,
)


def pending_sign_in(db: Session, tenant: Tenant, step: SecondStep) -> str:
    """The value the browser holds between the password and the code."""
    kind = second_factor.Ticket.CODE if step.enrolled else second_factor.Ticket.ENROL
    return second_factor.issue_ticket(
        db,
        tenant_id=tenant.id,
        party_id=step.party_id,
        kind=kind,
        binding_id=step.binding_id,
    )


@dataclass(frozen=True, slots=True)
class PendingStep:
    #: True: enter a code. False: enrol an authenticator.
    code_only: bool
    #: Enrolment also asks for the code somebody gave the person.
    wants_enrolment_code: bool = False
    #: A code was mailed: only "Set up" on their own page does that.
    mailed: bool = False
    secret: str | None = None
    account: str = ""


def pending_step(db: Session, tenant: Tenant, value: str | None) -> PendingStep | None:
    """What the second-step page shows, or None when the sign-in must restart."""
    row = second_factor.ticket(
        db, tenant_id=tenant.id, value=value or "", kinds=_PENDING
    )
    if row is None:
        return None
    if row.kind == second_factor.Ticket.CODE.value:
        return PendingStep(code_only=True)
    try:
        secret = second_factor.enrolment_secret(db, row)
    except second_factor.PersonSecretError:
        secret = None
    email = db.scalar(
        select(Party.email).where(
            Party.tenant_id == tenant.id, Party.id == row.party_id
        )
    )
    return PendingStep(
        code_only=False,
        wants_enrolment_code=row.kind == second_factor.Ticket.ENROL.value,
        mailed=db.scalar(
            select(SecondStepTicket.id)
            .where(
                SecondStepTicket.tenant_id == tenant.id,
                SecondStepTicket.party_id == row.party_id,
                SecondStepTicket.kind == second_factor.Ticket.MAILED_CODE.value,
                SecondStepTicket.used_at.is_(None),
                SecondStepTicket.expires_at > datetime.now(UTC),
            )
            .limit(1)
        )
        is not None,
        secret=secret,
        account=email or "",
    )


@dataclass(frozen=True, slots=True)
class StepOutcome:
    #: "signed_in", "enrol_again", "refused", "locked", "unavailable" or
    #: "restart".
    result: str
    token: str | None = None
    #: A new pending value, after a recovery code.
    pending: str | None = None
    #: Shown once, after enrolment.
    recovery_codes: tuple[str, ...] = ()
    #: For the remembered-device cookie.
    device: str | None = None
    #: The signed-in person's account name, for the known-browser cookie.
    account: str = ""


def second_step(
    db: Session,
    tenant: Tenant,
    value: str | None,
    *,
    code: str,
    admission_permission: str,
    enrolment_code: str = "",
    remember: bool = False,
    previous_token: str | None = None,
    client_address: str | None = None,
    user_agent: str | None = None,
) -> StepOutcome:
    """Finish a pending sign-in. Never raises for a refusal: the caller's
    transaction must commit, or the count of wrong codes is lost."""
    _pending(db)
    evidence = Evidence(client_address, user_agent)
    tid = tenant.id
    seen = second_factor.ticket(db, tenant_id=tid, value=value or "", kinds=_PENDING)
    if seen is None:
        return StepOutcome("restart")
    pid = seen.party_id
    old = _live_session_party(db, tenant, previous_token)
    try:
        lock_parties(
            db, tenant_id=tid, party_ids=tuple(sorted({pid, *([old] if old else [])}))
        )
    except IdentityAdminRefusal:
        return StepOutcome("restart")
    # Again, now that a password change or a deactivation cannot pass.
    row = second_factor.ticket(db, tenant_id=tid, value=value or "", kinds=_PENDING)
    party = db.scalars(
        select(Party)
        .where(Party.tenant_id == tid, Party.id == pid)
        .execution_options(populate_existing=True)
    ).first()
    if row is None or party is None or not party.is_active:
        return StepOutcome("restart")
    try:
        _may_enter(db, tenant, party, admission_permission)
    except UnauthorizedError:
        return StepOutcome("restart")
    # the link may have been put off while this page waited; its connection's
    # row stays held, so it can't be put off before the session is made
    if row.binding_id is not None and not staff_sign_in.usable_link(
        db, tid, pid, row.binding_id
    ):
        return StepOutcome("restart")
    codes: tuple[str, ...] = ()
    device: str | None = None
    if row.kind == second_factor.Ticket.CODE.value:
        check = second_factor.check(db, tenant_id=tid, party_id=pid, code=code)
        if check.result == "recovery":
            if not second_factor.spend(db, row):
                return StepOutcome("restart")
            # The phone may be lost: end what it holds and enrol again.
            sessions.end_sessions(
                db, tenant_id=tid, party_id=pid, reason="recovery_code"
            )
            second_factor.end_devices(db, tenant_id=tid, party_id=pid)
            _step_event(db, tenant, pid, "second_step.recovery_used")
            again = second_factor.issue_ticket(
                db,
                tenant_id=tid,
                party_id=pid,
                kind=second_factor.Ticket.REENROL,
                binding_id=row.binding_id,
            )
            return StepOutcome("enrol_again", pending=again)
        if check.result == "totp" and not second_factor.spend(db, row):
            return StepOutcome("restart")
    else:
        confirmed = second_factor.confirm_enrolment(
            db, row, code=code, enrolment_code=enrolment_code
        )
        if isinstance(confirmed, second_factor.Check):
            check = confirmed
        else:
            check = second_factor.Check("totp")
            codes = tuple(confirmed)
            sessions.end_sessions(db, tenant_id=tid, party_id=pid, reason="enrolled")
            _step_event(db, tenant, pid, "second_step.enrolled")
    if check.result != "totp":
        _audit_step(db, tenant, pid, check.result, evidence)
        return StepOutcome(
            {"locked": "locked", "unopenable": "unavailable"}.get(
                check.result, "refused"
            )
        )
    if remember:
        device = second_factor.remember_device(db, tenant_id=tid, party_id=pid)
        if device is not None:
            _step_event(db, tenant, pid, "second_step.device_remembered")
    token = _issue_proved(
        db,
        tenant,
        pid,
        admission_permission,
        evidence,
        second_step_at=datetime.now(UTC),
        binding_id=row.binding_id,
    )
    if previous_token:
        _revoke(db, tenant, previous_token)
    return StepOutcome(
        "signed_in",
        token=token,
        recovery_codes=codes,
        device=device,
        account=normalize_email(party.email or ""),
    )


# ── A password chosen through a one-time link ───────────────────────────────


def set_password(db: Session, tenant: Tenant, link: str, password: str) -> bool:
    """Use a reset or invitation link. Signs nobody in: the person then signs in,
    second step and all. Every session and remembered device ends."""
    low, high = NEW_PASSWORD_LENGTHS
    if not (low <= len(password) <= high and _clean(password, high)):
        raise ValueError(f"A password needs {low} to {high} characters")
    _pending(db)
    used = one_time_links.redeem(db, tenant_id=tenant.id, token=link)
    if used is None:
        return False
    # Hashed only for a real link: a made-up one costs one query, not a hash.
    hashed = hash_password(password)
    pid, purpose = used
    tid = tenant.id
    try:
        lock_parties(db, tenant_id=tid, party_ids=(pid,))
    except IdentityAdminRefusal:
        return False
    # Behind the lock again: of two links used at once, one has changed the
    # password by now, and the other is for a password that is gone.
    if not one_time_links.still_fits(db, tenant_id=tid, token=link):
        return False
    party = db.scalars(
        select(Party)
        .where(Party.tenant_id == tid, Party.id == pid)
        .execution_options(populate_existing=True)
    ).first()
    hold = access_holds.current(db, tid, pid)
    if party is None or not party.is_active or (hold and not hold.read_only):
        return False
    credential = db.scalars(
        select(UserCredential)
        .where(UserCredential.tenant_id == tid, UserCredential.party_id == pid)
        .execution_options(populate_existing=True)
    ).first()
    # An invited account holds a password nobody chose, unless one was given or
    # changed on their own page and they have signed in with it.
    first = credential is None or (
        purpose == one_time_links.INVITATION
        and not _chose_before(db, tid, pid)
        and not _signed_in_by_password(db, tid, pid)
    )
    if credential is None:
        credential = UserCredential(tenant_id=tid, party_id=pid, password_hash=hashed)
        db.add(credential)
    else:
        credential.password_hash = hashed
    db.flush()
    sessions.end_sessions(db, tenant_id=tid, party_id=pid, reason="password_set")
    second_factor.end_devices(db, tenant_id=tid, party_id=pid)
    write_audit_event(
        db,
        tenant_id=tid,
        actor_type="user",
        actor_id=str(pid),
        actor_party_id=pid,
        action="credential.password.assigned",
        entity_type="credential",
        entity_id=str(credential.id),
    )
    db.flush()
    if not first:
        account_notices.tell(db, tid, pid, "password")
    return True


def _chose_before(db: Session, tenant_id: UUID, party_id: UUID) -> bool:
    """Whether a link of theirs was used before the one used just now."""
    used = db.scalar(
        select(func.count())
        .select_from(OneTimeLink)
        .where(
            OneTimeLink.tenant_id == tenant_id,
            OneTimeLink.party_id == party_id,
            OneTimeLink.used_at.is_not(None),
        )
    )
    return (used or 0) > 1


def _signed_in_by_password(db: Session, tenant_id: UUID, party_id: UUID) -> bool:
    found = db.scalar(
        select(func.count())
        .select_from(AuthSession)
        .where(
            AuthSession.tenant_id == tenant_id,
            AuthSession.party_id == party_id,
            AuthSession.began == staff_sign_in.PASSWORD,
        )
    )
    return bool(found)


def proven_sign_in(
    db: Session,
    tenant: Tenant,
    party_id: UUID,
    *,
    binding_id: UUID,
    admission_permission: str | None,
) -> SecondStep | None:
    """For a person an outside provider has just proved through their own link.
    Their code is always asked, also on a remembered device, so the provider
    alone never gets anybody in. None: not let in."""
    _pending(db)
    tid = tenant.id
    try:
        lock_parties(db, tenant_id=tid, party_ids=(party_id,))
    except IdentityAdminRefusal:
        return None
    party = db.scalars(
        select(Party)
        .where(Party.tenant_id == tid, Party.id == party_id)
        .execution_options(populate_existing=True)
    ).first()
    if party is None or not party.is_active or party.party_type != PartyType.person:
        return None
    try:
        _may_enter(db, tenant, party, admission_permission)
    except UnauthorizedError:
        return None
    if not staff_sign_in.usable_link(db, tid, party_id, binding_id):
        return None
    enrolled = second_factor.enrolled(db, tenant_id=tid, party_id=party_id)
    return SecondStep(party_id, enrolled, binding_id)


def request_password_reset(
    db: Session, tenant: Tenant, email: str, *, sign_in_url: str
) -> None:
    """Somebody forgot their password. The caller answers the same whatever
    happens here."""
    address = normalize_email(email)
    if not address or not _clean(address, MAX_EMAIL_LENGTH):
        return
    require_secret_key(tenant.id)  # the same for every address
    _pending(db)
    found = _find(db, tenant, address)
    if found is None or not found.is_active:
        return
    hold = access_holds.current(db, tenant.id, found.party_id)
    if hold is not None and not hold.read_only:
        return
    account_links.send(
        db,
        tenant_id=tenant.id,
        party_id=found.party_id,
        address=address,
        purpose=one_time_links.PASSWORD_RESET,
        sign_in_url=sign_in_url,
        requested_by=None,
    )


def withdraw(
    db: Session, tenant: Tenant, party_id: UUID, *, session_id: UUID | None = None
) -> int:
    """A person ends one of their own sessions, or all of them."""
    _pending(db)
    ended = sessions.end_sessions(
        db,
        tenant_id=tenant.id,
        party_id=party_id,
        reason="withdrawn",
        session_id=session_id,
    )
    if ended:
        write_audit_event(
            db,
            tenant_id=tenant.id,
            actor_type="user",
            actor_id=str(party_id),
            actor_party_id=party_id,
            action="session.ended",
            entity_type="auth_session",
            entity_id=str(session_id or party_id),
            details={"ended": ended},
        )
        db.flush()
    return ended


__all__ = [
    "withdraw",
    "proven_sign_in",
    "request_password_reset",
    "NEW_PASSWORD_LENGTHS",
    "Evidence",
    "PendingStep",
    "SecondStep",
    "StepOutcome",
    "pending_sign_in",
    "pending_step",
    "second_step",
    "set_password",
    "FAILURE_ACTION",
    "MAX_EMAIL_LENGTH",
    "MAX_PASSWORD_LENGTH",
    "SIGNOUT_ACTION",
    "SUCCESS_ACTION",
    "api_sign_in",
    "sign_in",
    "sign_out",
]


# Only public Kernel APIs are imported. This bounded operation guard is this
# module's own; the Kernel binding owner has its own.
_FAILED_ROOT = "_staff_auth_failed_identity_root"


def _hold_root(db: Session, root: SessionTransaction) -> None:
    if db.get_transaction() is root:
        db.info[_FAILED_ROOT] = root


@event.listens_for(Session, "before_commit")
def _refuse_failed_root(db: Session) -> None:
    root = db.get_transaction()
    if root is not None and db.info.get(_FAILED_ROOT) is root:
        raise ConflictSavepointProtocolError("identity root requires owner rollback")


@event.listens_for(Session, "after_transaction_end")
def _clear_root(db: Session, transaction: SessionTransaction) -> None:
    if transaction.parent is None and db.info.get(_FAILED_ROOT) is transaction:
        db.info.pop(_FAILED_ROOT, None)


def _pending(db: Session) -> None:
    # Passive collection membership: never load attributes to decide cleanliness.
    if db.new or db.dirty or db.deleted:
        raise ConflictSavepointProtocolError(
            "identity operation requires clean pending state"
        )


@dataclass
class _Operation:
    db: Session
    root: SessionTransaction
    savepoint: SessionTransaction | None = None
    failed: bool = False
    connection: Connection | None = None
    physical_root: RootTransaction | None = None
    physical_savepoint: NestedTransaction | None = None
    physical_guarded: bool = False
    physical_released: bool = False
    physical_recovery_started: bool = False
    physical_recovered: bool = False
    affected: list[tuple[object, tuple[str, ...]]] = field(default_factory=list)

    def track(self, row: object, attributes: tuple[str, ...]) -> None:
        from sqlalchemy import inspect

        self.check()
        state = inspect(row)
        if state is None or state.session is not self.db or not state.persistent:
            self.refuse()
        self.affected.append((row, attributes))

    def refuse(self) -> NoReturn:
        self.failed = True
        raise ConflictSavepointProtocolError("identity operation protocol differs")

    def check(self) -> None:
        try:
            _pending(self.db)
        except ConflictSavepointProtocolError:
            self.failed = True
            raise
        if (
            self.failed
            or self.db.get_transaction() is not self.root
            or not self.root.is_active
        ):
            self.refuse()
        if self.connection is not None:
            if (
                self.physical_root is None
                or not self.physical_root.is_active
                or self.connection.get_transaction() is not self.physical_root
            ):
                self.refuse()
            if (
                self.savepoint is not None
                and not self.physical_released
                and (
                    self.physical_savepoint is None
                    or not self.physical_savepoint.is_active
                    or self.connection.get_nested_transaction()
                    is not self.physical_savepoint
                )
            ):
                self.refuse()
        if self.savepoint is not None and not self.physical_released:
            state = current_conflict_savepoint(self.db)
            if (
                state is None
                or state.root is not self.root
                or state.savepoint is not self.savepoint
                or self.db.get_nested_transaction() is not self.savepoint
                # SA deactivates the ORM savepoint before physical RELEASE.
                or (
                    not self.savepoint.is_active
                    and state.phase is not ConflictSavepointPhase.RELEASE
                )
                or state.phase
                not in (ConflictSavepointPhase.BODY, ConflictSavepointPhase.RELEASE)
            ):
                self.refuse()


@contextmanager
def _operation(db: Session) -> Generator[_Operation, None, None]:
    # These are the first operations, before any connection, ORM refresh,
    # savepoint, callback or implicit autobegin. Preexisting state stays intact.
    _pending(db)
    root = db.get_transaction()
    if root is None or not root.is_active:
        raise ConflictSavepointProtocolError(
            "identity operation requires an active caller root"
        )
    owner = _Operation(db, root)

    def before_flush(*args: object) -> None:
        # All participating mutations are explicit Core statements. Never let
        # begin_nested/release or a callback flush a pending ORM object.
        owner.refuse()

    def before_execute(*args: object) -> None:
        owner.check()

    def cursor_check(*args: object) -> None:
        state = current_conflict_savepoint(db)
        if (
            state is not None
            and state.root is root
            and state.savepoint is owner.savepoint
            and state.phase is ConflictSavepointPhase.ROLLBACK
        ):
            if owner.physical_recovery_started:
                owner.physical_recovered = True
            return  # the public helper owns physical recovery, even after refusal
        owner.check()

    def before_commit(*args: object) -> None:
        owner.check()
        state = current_conflict_savepoint(db)
        if (
            owner.savepoint is None
            or state is None
            or state.savepoint is not owner.savepoint
            or state.phase is not ConflictSavepointPhase.RELEASE
        ):
            owner.refuse()

    def no_physical_completion(*args: object) -> None:
        owner.refuse()

    def physical_savepoint_event(*args: object) -> None:
        # An enclosing harness may restart its SAVEPOINT from
        # after_transaction_end once this operation's own savepoint has
        # ended; a new savepoint during BODY still refuses.
        state = current_conflict_savepoint(db)
        if (
            state is not None
            and state.savepoint is owner.savepoint
            and db.get_nested_transaction() is not owner.savepoint
            and (
                (
                    state.phase is ConflictSavepointPhase.RELEASE
                    and owner.physical_released
                )
                or (
                    state.phase is ConflictSavepointPhase.ROLLBACK
                    and owner.physical_recovery_started
                )
            )
        ):
            return
        owner.refuse()

    def physical_release(*args: object) -> None:
        state = current_conflict_savepoint(db)
        if (
            state is None
            or state.savepoint is not owner.savepoint
            or state.phase is not ConflictSavepointPhase.RELEASE
        ):
            owner.refuse()
        owner.check()
        owner.physical_released = True

    def physical_recovery(*args: object) -> None:
        state = current_conflict_savepoint(db)
        if (
            state is None
            or state.savepoint is not owner.savepoint
            or state.phase is not ConflictSavepointPhase.ROLLBACK
        ):
            owner.refuse()
        owner.physical_recovery_started = True

    physical_listeners = (
        ("before_cursor_execute", cursor_check),
        ("after_cursor_execute", cursor_check),
        ("commit", no_physical_completion),
        ("rollback", no_physical_completion),
        ("savepoint", physical_savepoint_event),
        ("release_savepoint", physical_release),
        ("rollback_savepoint", physical_recovery),
    )
    listeners = (
        ("before_flush", before_flush),
        ("do_orm_execute", before_execute),
        ("before_commit", before_commit),
    )
    for name, callback in listeners:
        event.listen(db, name, callback)
    connection = None
    completed = False
    try:
        with db.no_autoflush:
            owner.check()
            with conflict_savepoint(db):
                state = current_conflict_savepoint(db)
                if state is None or state.root is not root:
                    owner.refuse()
                owner.savepoint = state.savepoint
                owner.check()
                # Force the actual SAVEPOINT before any product query/mutation.
                # Opening hooks cannot flush: the guard was installed before
                # begin_nested. A hook-produced pending value is never refreshed.
                connection = db.connection()
                owner.connection = connection
                owner.physical_root = connection.get_transaction()
                owner.physical_savepoint = connection.get_nested_transaction()
                owner.check()
                for name, callback in physical_listeners:
                    event.listen(connection, name, callback)
                owner.physical_guarded = True
                yield owner
                owner.check()
            owner.savepoint = None
            owner.check()
            completed = True
    finally:
        preserving_primary = exc_info()[0] is not None
        cleanup_failed = False
        if not completed and db.get_transaction() is root and root.is_active:
            if owner.connection is not None and (
                owner.physical_root is None
                or not owner.physical_root.is_active
                or owner.connection.get_transaction() is not owner.physical_root
                or (owner.physical_guarded and not owner.physical_recovered)
            ):
                _hold_root(db, root)
            if not (db.new or db.dirty or db.deleted):
                from sqlalchemy import inspect

                for row, attributes in owner.affected:
                    if db.new or db.dirty or db.deleted:
                        _hold_root(db, root)
                        break
                    row_state = inspect(row)
                    if (
                        row_state is not None
                        and row_state.session is db
                        and row_state.persistent
                    ):
                        try:
                            # Core writes do not create UOW dirty snapshots.
                            # Expire ONLY known clean affected fields after the
                            # owning SP recovers, never unrelated caller state.
                            db.expire(row, attribute_names=list(attributes))
                        except BaseException:
                            _hold_root(db, root)
            else:
                _hold_root(db, root)
        owner.affected.clear()
        if connection is not None:
            for name, callback in physical_listeners:
                try:
                    if event.contains(connection, name, callback):
                        event.remove(connection, name, callback)
                except BaseException:
                    cleanup_failed = True
        for name, callback in listeners:
            try:
                if event.contains(db, name, callback):
                    event.remove(db, name, callback)
            except BaseException:
                cleanup_failed = True
        if cleanup_failed:
            _hold_root(db, root)
            if not preserving_primary:
                raise ConflictSavepointProtocolError(
                    "identity operation guard cleanup differs"
                )
        # Recovery hooks may not leave work outside the recovered SAVEPOINT.
        # Do not replace the primary exception or clear any pending values.
        if db.get_transaction() is root and (db.new or db.dirty or db.deleted):
            _hold_root(db, root)


def _refresh_sessions(
    db: Session, ids: tuple[object, ...], *, owner: _Operation
) -> None:
    """Owners refresh only already-cached CLEAN affected revocation attributes."""
    from dotmac_kernel.models import AuthSession
    from sqlalchemy import inspect

    _pending(db)
    wanted = set(ids)
    for row in tuple(db.identity_map.values()):
        if isinstance(row, AuthSession):
            identity = inspect(row).identity
            if identity is not None and identity[0] in wanted:
                owner.track(row, ("revoked_at", "updated_at"))
                _pending(db)
                db.refresh(row, attribute_names=["revoked_at", "updated_at"])
                _pending(db)
