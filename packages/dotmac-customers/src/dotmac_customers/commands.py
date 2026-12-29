"""Audited customer commands: each change and its audit entry are one unit.

The account services flush and leave the audit to the caller. These commands
are that caller for the screens: the change and the audit row share one
savepoint, so a failed audit leaves no change behind, and a change that alters
nothing writes no audit row. Permission and CSRF are the route's decisions.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from uuid import UUID

from dotmac_kernel import portal_auth
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.models import Party, PortalAccess
from dotmac_kernel.transactions import conflict_savepoint
from dotmac_kernel.web_surfaces import CUSTOMER
from dotmac_party import PartyChangeRefused, Through, set_name
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_customers import points, service, standing
from dotmac_customers.contacts import end_roles
from dotmac_customers.contracts import (
    AccountStatus,
    Conflict,
    NotFound,
    OpenCompanyAccount,
    OpenPersonAccount,
    SetCustomerProfile,
)
from dotmac_customers.models import CUSTOMER_STEPS, CustomerAccount, PortalRole
from dotmac_customers.openers import CUSTOMER_OPENER
from dotmac_customers.ports import current_ports

__all__ = [
    "AUDIT_ACTIONS",
    "AUDIT_OPEN",
    "AUDIT_PROFILE",
    "AUDIT_RENAME",
    "AUDIT_ROLE_END",
    "AUDIT_ROLE_GIVE",
    "AUDIT_SIGN_IN",
    "AUDIT_STATUS",
    "AUDIT_TERMS",
    "CommandResult",
    "act_on_customer",
    "allowed_status_targets",
    "change_customer_status",
    "customer_version",
    "edit_customer",
    "fingerprint",
    "lock_customer_version",
    "open_customer",
    "read_customer_version",
    "rename_customer",
    "update_customer_profile",
]

AUDIT_OPEN = "customers.account.open"
AUDIT_RENAME = "customers.account.rename"
AUDIT_STATUS = "customers.account.status"
AUDIT_PROFILE = "customers.account.profile"
AUDIT_SIGN_IN = "customers.account.signin_ended"
AUDIT_TERMS = "customers.account.terms_accepted"
AUDIT_ROLE_GIVE = "customers.portal_role.give"
AUDIT_ROLE_END = "customers.portal_role.end"
AUDIT_ACTIONS = (
    AUDIT_OPEN,
    AUDIT_RENAME,
    AUDIT_STATUS,
    AUDIT_PROFILE,
    AUDIT_SIGN_IN,
    AUDIT_TERMS,
    AUDIT_ROLE_GIVE,
    AUDIT_ROLE_END,
    "customers.contact.add",
    "customers.contact.change",
    "customers.contact.mark",
    "customers.address.add",
    "customers.address.change",
)

#: Moves the screen offers. CLOSED is left only by a reopen (never to SUSPENDED).
_REOPEN_TARGETS = (AccountStatus.NEW, AccountStatus.ACTIVE)


@dataclass(frozen=True, slots=True)
class CommandResult:
    account: CustomerAccount
    changed: bool


def allowed_status_targets(status: AccountStatus) -> tuple[AccountStatus, ...]:
    """The statuses an account in ``status`` may be moved to."""
    status = AccountStatus(status)
    if status is AccountStatus.CLOSED:
        return _REOPEN_TARGETS
    return tuple(sorted(service._TRANSITIONS[status], key=lambda s: s.value))


def _audit(
    db: Session,
    scope: TenantScope,
    actor_party_id: UUID,
    action: str,
    account_id: UUID,
    details: dict[str, object],
) -> None:
    write_audit_event(
        db,
        tenant_id=scope.tenant_id,
        actor_party_id=actor_party_id,
        actor_type="user",
        actor_id=str(actor_party_id),
        action=action,
        entity_type="customer_account",
        entity_id=str(account_id),
        details=details,
    )


def audit(
    db: Session,
    scope: TenantScope,
    actor_party_id: UUID,
    action: str,
    account_id: UUID,
    details: dict[str, object],
) -> None:
    """For this module's other commands: history hangs on the customer."""
    _audit(db, scope, actor_party_id, action, account_id, details)


def act_on_customer(
    db: Session,
    *,
    scope: TenantScope,
    actor_party_id: UUID,
    account_id: UUID,
    step: str,
    reason: str = "",
) -> CommandResult:
    """One named step of the definition, under the row lock. The reason is kept
    in the history; a loaded module's condition may refuse."""
    found = next((s for s in CUSTOMER_STEPS if s.code == step), None)
    if found is None:
        raise Conflict("unknown step", refusal="transition")
    if found.reason and not reason.strip():
        raise Conflict("give the reason", refusal="reason")
    with conflict_savepoint(db):
        account = service._locked_account(db, scope=scope, account_id=account_id)
        before = account.status
        if before.value not in found.from_states:
            raise Conflict("this step is not possible now", refusal="transition")
        for condition in points.by_code(points.STATUS_CONDITIONS_POINT).values():
            if step in condition.actions:  # type: ignore[attr-defined]
                said = condition.check(db, scope.tenant_id, account_id)  # type: ignore[attr-defined]
                if said:
                    raise Conflict(said, refusal="condition")
        if found.to == AccountStatus.CLOSED.value and (
            said := standing.why_not(db, scope.tenant_id, account_id)
        ):
            raise Conflict(said, refusal="condition")
        service.move_account(db, account, AccountStatus(found.to))
        service.dated_status(db, account)
        db.flush()
        if account.status is AccountStatus.CLOSED:
            _end_portal(db, scope, actor_party_id, account)
        _audit(
            db,
            scope,
            actor_party_id,
            AUDIT_STATUS,
            account_id,
            {
                "from": before.value,
                "to": found.to,
                "step": step,
                "reason": reason.strip(),
            },
        )
    return CommandResult(account, True)


def _still_needed(
    db: Session, tenant_id: UUID, person_id: UUID, account_id: UUID
) -> bool:
    """Whether the person's sign-in reaches another account that is not closed:
    their own, one a module links them to, or one they were given."""
    reached = points.portal_accounts()[CUSTOMER](person_id).subquery()
    own = select(CustomerAccount.id).where(
        CustomerAccount.tenant_id == tenant_id,
        CustomerAccount.id.in_(select(reached.c.id)),
        CustomerAccount.id != account_id,
        CustomerAccount.status != AccountStatus.CLOSED,
    )
    given = select(PortalRole.account_id).where(
        PortalRole.tenant_id == tenant_id,
        PortalRole.person_party_id == person_id,
        PortalRole.account_id != account_id,
        PortalRole.status == "active",
        points.holds_contact(),
    )
    return any(db.scalar(found.limit(1)) for found in (own, given))


def _end_portal(
    db: Session, scope: TenantScope, actor_party_id: UUID, account: CustomerAccount
) -> None:
    """A closed account keeps nobody: what others were given on it ends, and a
    sign-in that then serves nothing else is withdrawn. A reopen restores
    neither."""
    given = db.scalars(
        select(PortalRole.person_party_id)
        .where(
            PortalRole.tenant_id == scope.tenant_id,
            PortalRole.account_id == account.id,
            PortalRole.status == "active",
        )
        .distinct()
    ).all()
    for person_id in given:
        end_roles(
            db,
            scope.tenant_id,
            person_id,
            "Account closed",
            cause="account_closed",
            account_id=account.id,
            by=actor_party_id,
        )
    own = () if account.party_id is None else (account.party_id,)
    stopped = []
    for person_id in {*given, *own}:
        access = db.scalar(
            select(PortalAccess).where(
                PortalAccess.tenant_id == scope.tenant_id,
                PortalAccess.audience == CUSTOMER,
                PortalAccess.party_id == person_id,
                PortalAccess.is_active.is_(True),
            )
        )
        if access is None or _still_needed(db, scope.tenant_id, person_id, account.id):
            continue
        portal_auth.withdraw_access(db, access)
        stopped.append(str(person_id))
    if stopped:
        _audit(
            db,
            scope,
            actor_party_id,
            AUDIT_SIGN_IN,
            account.id,
            {"what": "stopped", "parties": sorted(stopped)},
        )


def end_own_sign_in(db: Session, tenant_id: UUID, account_id: UUID) -> None:
    """After a job closed an account: the holder's sign-in is withdrawn where it
    serves nothing else."""
    account = db.get(CustomerAccount, account_id)
    if account is None or account.tenant_id != tenant_id or account.party_id is None:
        return
    access = db.scalar(
        select(PortalAccess).where(
            PortalAccess.tenant_id == tenant_id,
            PortalAccess.audience == CUSTOMER,
            PortalAccess.party_id == account.party_id,
            PortalAccess.is_active.is_(True),
        )
    )
    if access is None or _still_needed(db, tenant_id, account.party_id, account.id):
        return
    portal_auth.withdraw_access(db, access)
    write_audit_event(
        db,
        tenant_id=tenant_id,
        actor_type="system",
        actor_id=None,
        action=AUDIT_SIGN_IN,
        entity_type="customer_account",
        entity_id=str(account.id),
        details={"what": "stopped", "parties": [str(account.party_id)]},
    )


def open_customer(
    db: Session,
    *,
    scope: TenantScope,
    actor_party_id: UUID,
    command: OpenPersonAccount | OpenCompanyAccount,
    can: Callable[[str], bool] = lambda _: False,
) -> CommandResult:
    """``can`` says which likely doubles the person may be shown; without it,
    none."""
    ports = current_ports()
    with conflict_savepoint(db):
        holder = service.open_person_account(
            db,
            scope=scope,
            command=command,
            next_number=lambda key: ports.next_number(db, scope, key),
            actor=actor_party_id,
            can=can,
        )
        account = holder.account
        _audit(
            db,
            scope,
            actor_party_id,
            AUDIT_OPEN,
            account.id,
            {
                "number": account.account_number,
                "status": account.status.value,
                "party_id": service.holder_party_id(
                    db, scope=scope, account_id=account.id
                ),
            },
        )
    return CommandResult(account, True)


def keep_came_by(db: Session, tenant_id: UUID, account_id: UUID, source: str) -> None:
    """Said once, by whoever opened the account from a lead."""
    account = db.get(CustomerAccount, account_id)
    if account is None or account.tenant_id != tenant_id or account.came_by:
        return
    account.came_by = source[:80]
    db.flush()


def customer_for_party(
    db: Session, *, scope: TenantScope, actor_party_id: UUID, party_id: UUID
) -> UUID:
    """The account a person or company holds, opened from what Party already
    says if there is none. Nothing is typed again."""
    ports = current_ports()
    party = db.get(Party, party_id)
    if party is None or party.tenant_id != scope.tenant_id:
        raise NotFound("there is no such person or company")
    with conflict_savepoint(db):
        holder = service.ensure_party_account_holder(
            db,
            scope=scope,
            party_system=service.PARTY_SYSTEM,
            party_reference=str(party_id),
            role=service.PartyReferenceRole.ACCOUNT_HOLDER,
            display_name=party.display_name,
            account_number=lambda: ports.next_number(
                db, scope, service.ACCOUNT_NUMBER_KEY
            ),
        )
        if holder.created:
            _audit(
                db,
                scope,
                actor_party_id,
                AUDIT_OPEN,
                holder.account.id,
                {
                    "number": holder.account.account_number,
                    "status": holder.account.status.value,
                    "party_id": str(party_id),
                },
            )
    return holder.account.id


def _customers_only(right: str) -> bool:
    return right == CUSTOMER_OPENER.change_right


def rename_customer(
    db: Session,
    *,
    scope: TenantScope,
    actor_party_id: UUID,
    account_id: UUID,
    display_name: str,
    can: Callable[[str], bool] | None = None,
) -> CommandResult:
    """The name is the person's or company's, so it is changed there and every
    account of theirs follows. ``can``: the actor's rights; without it only the
    customers' change right is taken for granted, and a name that other running
    records (a supplier, a staff member) also show is refused."""
    with conflict_savepoint(db):
        account = service.get_account(db, scope=scope, account_id=account_id)
        assert account is not None
        before = account.display_name
        account = service.rename_account(
            db, scope=scope, account_id=account_id, display_name=display_name
        )
        if account.display_name == before:
            return CommandResult(account, False)
        if account.party_id is not None:
            try:
                set_name(
                    db,
                    scope=scope,
                    can=can or _customers_only,
                    actor=actor_party_id,
                    through=Through(CUSTOMER_OPENER.code, account.id),
                    party_id=account.party_id,
                    name=account.display_name,
                )
            except PartyChangeRefused as refused:
                raise Conflict(
                    "the name also stands on records you may not change"
                ) from refused
        _audit(
            db,
            scope,
            actor_party_id,
            AUDIT_RENAME,
            account.id,
            {"from": before, "to": account.display_name},
        )
    return CommandResult(account, True)


def change_customer_status(
    db: Session,
    *,
    scope: TenantScope,
    actor_party_id: UUID,
    account_id: UUID,
    target: AccountStatus,
    expected: AccountStatus | None = None,
) -> CommandResult:
    """Move the account; when ``expected`` is given it must still be the stored
    status (checked under the row lock), else the change is refused as stale."""
    target = AccountStatus(target)
    with conflict_savepoint(db):
        current = service._locked_account(db, scope=scope, account_id=account_id)
        before = current.status
        if expected is not None and before != expected:
            raise Conflict("stale: the customer changed since it was shown")
        if target == before:
            return CommandResult(current, False)
        if before is AccountStatus.CLOSED:
            if target not in _REOPEN_TARGETS:
                raise Conflict(
                    "a closed customer account can only be reopened",
                    refusal="closed_reopen",
                )
            service.reopen_account(
                db, scope=scope, account_id=account_id, target=target
            )
        else:
            if target is AccountStatus.CLOSED and (
                said := standing.why_not(db, scope.tenant_id, account_id)
            ):
                raise Conflict(said, refusal="condition")
            service.transition_account(
                db, scope=scope, account_id=account_id, target=target
            )
            if target is AccountStatus.CLOSED:
                _end_portal(db, scope, actor_party_id, current)
        _audit(
            db,
            scope,
            actor_party_id,
            AUDIT_STATUS,
            account_id,
            {"from": before.value, "to": target.value},
        )
    return CommandResult(current, True)


def update_customer_profile(
    db: Session,
    *,
    scope: TenantScope,
    actor_party_id: UUID,
    account_id: UUID,
    segment: str | None,
    notes: str | None,
) -> CommandResult:
    with conflict_savepoint(db):
        account = service.get_account(db, scope=scope, account_id=account_id)
        assert account is not None
        profile = service.get_profile(
            db, scope=scope, account_id=account_id, refresh=True
        )
        old_segment = profile.segment if profile else None
        old_notes = profile.notes if profile else None
        service.set_profile(
            db,
            scope=scope,
            command=SetCustomerProfile(account_id, segment, notes),
        )
        profile = service.get_profile(db, scope=scope, account_id=account_id)
        assert profile is not None
        details: dict[str, object] = {}
        if profile.segment != old_segment:
            details["segment"] = {"from": old_segment, "to": profile.segment}
        if profile.notes != old_notes:
            details["notes_changed"] = True
        if not details:
            return CommandResult(account, False)
        _audit(db, scope, actor_party_id, AUDIT_PROFILE, account_id, details)
    return CommandResult(account, True)


def fingerprint(
    display_name: str, status: str, segment: str | None, notes: str | None
) -> str:
    """The one version of a customer, as text, from the four stored values it
    covers. The list, the preview, the page and the form all show this."""
    parts = [display_name, AccountStatus(status).value, segment or "", notes or ""]
    return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()[:16]


def customer_version(
    account: CustomerAccount, segment: str | None, notes: str | None
) -> str:
    """The version of what ``edit_customer`` changes: a fingerprint of the stored
    name, status, segment and notes (no column, no migration). Two people who open
    the same customer see the same value, and it changes whenever any of those
    four does, however it changed (a rename, a status move, a profile edit)."""
    return fingerprint(
        account.display_name, AccountStatus(account.status).value, segment, notes
    )


def lock_customer_version(
    db: Session, *, scope: TenantScope, account_id: UUID
) -> str | None:
    """The version as stored now, with the account row locked (``FOR UPDATE``),
    or ``None`` when it is not the tenant's. What the shared action runner
    compares a submitted version against."""
    try:
        account = service._locked_account(db, scope=scope, account_id=account_id)
    except NotFound:
        return None
    profile = service.get_profile(db, scope=scope, account_id=account_id, refresh=True)
    return customer_version(
        account,
        profile.segment if profile else None,
        profile.notes if profile else None,
    )


def read_customer_version(
    db: Session, *, scope: TenantScope, account_id: UUID
) -> str | None:
    """The version as stored now, or ``None`` when the account is not the
    tenant's. Read it with the form; hand it back to ``edit_customer``."""
    account = service.get_account(
        db, scope=scope, account_id=account_id, required=False
    )
    if account is None:
        return None
    profile = service.get_profile(db, scope=scope, account_id=account_id, refresh=True)
    return customer_version(
        account,
        profile.segment if profile else None,
        profile.notes if profile else None,
    )


def edit_customer(
    db: Session,
    *,
    scope: TenantScope,
    actor_party_id: UUID,
    account_id: UUID,
    display_name: str,
    segment: str | None,
    notes: str | None,
    expected_version: str,
    can: Callable[[str], bool] | None = None,
) -> CommandResult:
    """Rename and set the profile as one unit: both are applied or neither.

    ``expected_version`` is the ``customer_version`` the person saw, and it is
    required: it is compared under the account's row lock, so two people editing
    at once cannot both win; the second gets ``Conflict`` (the customer changed
    since it was shown) and nothing is written. There is no way to skip it."""
    with conflict_savepoint(db):
        current = service._locked_account(db, scope=scope, account_id=account_id)
        profile = service.get_profile(
            db, scope=scope, account_id=account_id, refresh=True
        )
        seen = customer_version(
            current,
            profile.segment if profile else None,
            profile.notes if profile else None,
        )
        if seen != expected_version:
            raise Conflict("stale: the customer changed since it was shown")
        renamed = rename_customer(
            db,
            scope=scope,
            actor_party_id=actor_party_id,
            account_id=account_id,
            display_name=display_name,
            can=can,
        )
        profiled = update_customer_profile(
            db,
            scope=scope,
            actor_party_id=actor_party_id,
            account_id=account_id,
            segment=segment,
            notes=notes,
        )
    return CommandResult(renamed.account, renamed.changed or profiled.changed)
