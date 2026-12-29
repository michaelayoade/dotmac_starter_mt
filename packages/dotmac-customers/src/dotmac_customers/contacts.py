"""Contacts of a customer and their marks; and who has which mark.

``marked`` is the one answer to "who gets this kind of message". Sending and
the customer's own address are not decided here: a mark never takes anything
from the customer.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel import portal_auth
from dotmac_kernel.audit_record import acting
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.models import Party
from dotmac_kernel.transactions import conflict_savepoint
from dotmac_party import (
    BOTH_CUSTOMERS,
    NewPerson,
    PartyMergeRefused,
    existing_party,
    make_person,
    remember,
    ways_seen,
)
from dotmac_party.models import CompanyContact
from sqlalchemy.orm import Session

from dotmac_customers import points, service
from dotmac_customers.contracts import (
    PARTY_SYSTEM,
    Conflict,
    NotFound,
    PartyReferenceRole,
)
from dotmac_customers.models import (
    ContactMark,
    CustomerAccount,
    CustomerContact,
    CustomerPartyReference,
    PortalRole,
)

AUDIT_CONTACT = "customers.contact.add"
AUDIT_CONTACT_CHANGE = "customers.contact.change"
AUDIT_MARK = "customers.contact.mark"


@dataclass(frozen=True, slots=True)
class MarkedContact:
    contact_id: UUID
    party_id: UUID


def _contact(db: Session, tenant_id: UUID, contact_id: UUID) -> CustomerContact:
    found = db.scalar(
        sa.select(CustomerContact)
        .where(
            CustomerContact.tenant_id == tenant_id,
            CustomerContact.id == contact_id,
        )
        .with_for_update()
    )
    if found is None:
        raise NotFound("this contact was not found")
    return found


def add_contact(
    db: Session,
    *,
    scope: TenantScope,
    can: Callable[[str], bool],
    actor: UUID,
    account_id: UUID,
    person: NewPerson | UUID,
    role_or_function: str | None = None,
    emergency: bool = False,
    notes: str | None = None,
) -> CustomerContact:
    """A new person, or one already seen, as a contact. No marks."""
    from dotmac_customers.commands import audit

    tenant_id = scope.tenant_id
    service.get_account(db, scope=scope, account_id=account_id)
    with conflict_savepoint(db):
        if isinstance(person, UUID):
            party_id = existing_party(db, scope=scope, can=can, party_id=person).id
        else:
            if not person.reach:
                raise Conflict("a contact has a phone, e-mail or other way")
            party_id = make_person(db, scope=scope, can=can, actor=actor, person=person)
        ways = ways_seen(tenant_id, ended=True).subquery()
        if not db.scalar(
            sa.select(ways.c.id).where(ways.c.party_id == party_id).limit(1)
        ):
            raise Conflict("a contact has a phone, e-mail or other way")
        contact = CustomerContact(
            tenant_id=tenant_id,
            account_id=account_id,
            party_id=party_id,
            role_or_function=role_or_function,
            emergency=emergency,
            may_act=False,
            notes=notes,
            active=True,
        )
        db.add(contact)
        db.flush()
        remember(db, tenant_id)
        audit(db, scope, actor, AUDIT_CONTACT, account_id, {"contact": str(contact.id)})
    return contact


def lock_person(db: Session, tenant_id: UUID, person_id: UUID) -> None:
    db.execute(
        sa.select(Party.id)
        .where(Party.tenant_id == tenant_id, Party.id == person_id)
        .with_for_update()
    )


def is_contact(
    db: Session, tenant_id: UUID, account: CustomerAccount, person_id: UUID
) -> bool:
    """An active contact of this customer: one of its own, or one of the company
    behind it. The one question for giving a right and for ending it."""
    if db.scalar(
        sa.select(CustomerContact.id)
        .where(
            CustomerContact.tenant_id == tenant_id,
            CustomerContact.account_id == account.id,
            CustomerContact.party_id == person_id,
            CustomerContact.active.is_(True),
        )
        .limit(1)
    ):
        return True
    return account.party_id is not None and bool(
        db.scalar(
            sa.select(CompanyContact.id)
            .where(
                CompanyContact.tenant_id == tenant_id,
                CompanyContact.company_party_id == account.party_id,
                CompanyContact.person_party_id == person_id,
                CompanyContact.active.is_(True),
            )
            .limit(1)
        )
    )


def set_active(
    db: Session, *, scope: TenantScope, actor: UUID, contact_id: UUID, active: bool
) -> None:
    """End or bring back. Coming back, every mark is off."""
    from dotmac_customers.commands import audit

    with conflict_savepoint(db):
        # the person first, as Party's page does: two ends at the same moment
        # would each still see the other's row
        person_id = db.scalar(
            sa.select(CustomerContact.party_id).where(
                CustomerContact.tenant_id == scope.tenant_id,
                CustomerContact.id == contact_id,
            )
        )
        if person_id is not None:
            lock_person(db, scope.tenant_id, person_id)
        contact = _contact(db, scope.tenant_id, contact_id)
        if contact.active is active:
            return
        contact.active, contact.may_act = active, False
        _stop_marks(db, scope.tenant_id, [contact.id])
        db.flush()
        account = db.get(CustomerAccount, contact.account_id)
        assert account is not None
        if not active and not is_contact(
            db, scope.tenant_id, account, contact.party_id
        ):
            end_roles(
                db,
                scope.tenant_id,
                contact.party_id,
                "Contact ended",
                cause="contact_ended",
                account_id=contact.account_id,
                by=actor,
            )
        db.flush()
        audit(
            db,
            scope,
            actor,
            AUDIT_CONTACT_CHANGE,
            contact.account_id,
            {"contact": str(contact.id), "active": active},
        )


def change_contact(
    db: Session,
    *,
    scope: TenantScope,
    actor: UUID,
    contact_id: UUID,
    values: Mapping[str, object],
) -> None:
    """Relationship, emergency, notes and, by staff, "may act"."""
    from dotmac_customers.commands import audit

    allowed = {"role_or_function", "emergency", "notes", "may_act"}
    if set(values) - allowed:
        raise Conflict("this cannot be changed here")
    with conflict_savepoint(db):
        contact = _contact(db, scope.tenant_id, contact_id)
        if values.get("may_act") and not contact.active:
            raise Conflict("this contact has ended")
        changed = sorted(n for n, v in values.items() if getattr(contact, n) != v)
        if not changed:
            return
        for name in changed:
            setattr(contact, name, values[name])
        db.flush()
        audit(
            db,
            scope,
            actor,
            AUDIT_CONTACT_CHANGE,
            contact.account_id,
            {"contact": str(contact.id), "fields": changed},
        )


def set_mark(
    db: Session,
    *,
    scope: TenantScope,
    actor: UUID,
    contact_id: UUID,
    mark: str,
    on: bool,
    by_customer: bool = False,
) -> None:
    """Confirm or take away one mark. ``by_customer`` is set by the road."""
    from dotmac_customers.commands import audit

    kinds = points.by_code(points.MARKS_POINT)
    if mark not in kinds:
        raise Conflict("this kind of message is not offered")
    if by_customer and kinds[mark].staff_only:  # type: ignore[attr-defined]
        raise Conflict("only staff set this mark")
    with conflict_savepoint(db):
        contact = _contact(db, scope.tenant_id, contact_id)
        if not contact.active:
            raise Conflict("this contact has ended")
        row = db.scalar(
            sa.select(ContactMark).where(
                ContactMark.tenant_id == scope.tenant_id,
                ContactMark.contact_id == contact_id,
                ContactMark.mark == mark,
            )
        )
        if row is None:
            if not on:
                return
            row = ContactMark(
                tenant_id=scope.tenant_id, contact_id=contact_id, mark=mark
            )
            db.add(row)
        row.confirmed_at = datetime.now(UTC) if on else None
        row.confirmed_by = actor if on else None
        db.flush()
        audit(
            db,
            scope,
            actor,
            AUDIT_MARK,
            contact.account_id,
            {"contact": str(contact_id), "mark": mark, "on": on},
        )


def marked(
    db: Session, *, scope: TenantScope, account_id: UUID
) -> dict[str, tuple[MarkedContact, ...]]:
    """Who has which mark: confirmed marks of active contacts, only for kinds
    whose module is loaded. Every offered kind is a key."""
    kinds = points.by_code(points.MARKS_POINT)
    found: dict[str, list[MarkedContact]] = {code: [] for code in kinds}
    rows = db.execute(
        sa.select(ContactMark.mark, CustomerContact.id, CustomerContact.party_id)
        .join(
            CustomerContact,
            sa.and_(
                CustomerContact.tenant_id == ContactMark.tenant_id,
                CustomerContact.id == ContactMark.contact_id,
            ),
        )
        .where(
            ContactMark.tenant_id == scope.tenant_id,
            CustomerContact.account_id == account_id,
            CustomerContact.active.is_(True),
            ContactMark.confirmed_at.is_not(None),
        )
        .order_by(CustomerContact.id)
    )
    for mark, contact_id, party_id in rows:
        if mark in found:
            found[mark].append(MarkedContact(contact_id, party_id))
    return {code: tuple(items) for code, items in found.items()}


def _stop_marks(db: Session, tenant_id: UUID, contact_ids: list[UUID]) -> None:
    db.execute(
        sa.update(ContactMark)
        .where(
            ContactMark.tenant_id == tenant_id,
            ContactMark.contact_id.in_(contact_ids),
        )
        .values(confirmed_at=None, confirmed_by=None)
    )


def end_roles(
    db: Session,
    tenant_id: UUID,
    person_id: UUID,
    why: str,
    *,
    cause: str,
    account_id: UUID | None = None,
    by: UUID | None = None,
) -> list[str]:
    """End what a person was given, on one account or on all, by the step
    ``end`` with what ended it. Kept, never deleted: coming back as a contact
    revives nothing."""
    where = [
        PortalRole.tenant_id == tenant_id,
        PortalRole.person_party_id == person_id,
        PortalRole.status == "active",
    ]
    if account_id is not None:
        where.append(PortalRole.account_id == account_id)
    rows = list(db.scalars(sa.select(PortalRole).where(*where).with_for_update()))
    if not rows:
        return []
    # imported here: the manifest stands on this file
    from dotmac_customers.manifest import module

    with acting(db, module, PortalRole, "end", cause=cause):
        for found in rows:
            ended: PortalRole = found
            ended.status = "ended"
            ended.ended_at, ended.ended_by = datetime.now(UTC), by
            ended.ended_why = why
    return [str(row.id) for row in rows]


def rights_lacked(
    db: Session, tenant_id: UUID, keep_id: UUID, drop_id: UUID
) -> list[tuple[str, int]]:
    """Party's merge hook: what the merged person may see in the portal and the
    kept one may not."""
    rows = db.execute(
        sa.select(
            PortalRole.person_party_id, PortalRole.account_id, PortalRole.role
        ).where(
            PortalRole.tenant_id == tenant_id,
            PortalRole.person_party_id.in_((keep_id, drop_id)),
            PortalRole.status == "active",
        )
    ).all()
    kept = {(account, role) for who, account, role in rows if who == keep_id}
    lacked = sum(1 for who, a, r in rows if who == drop_id and (a, r) not in kept)
    return [("portal right", lacked)] if lacked else []


def company_contact_ended(
    db: Session, tenant_id: UUID, company_party_id: UUID, person_party_id: UUID
) -> None:
    """Party's hook: a company's contact ended."""
    for account in db.scalars(
        sa.select(CustomerAccount).where(
            CustomerAccount.tenant_id == tenant_id,
            CustomerAccount.party_id == company_party_id,
        )
    ):
        # still a contact of the customer itself: what they were given stays
        if is_contact(db, tenant_id, account, person_party_id):
            continue
        end_roles(
            db,
            tenant_id,
            person_party_id,
            "Contact ended",
            cause="contact_ended",
            account_id=account.id,
        )


def _move_references(
    db: Session, tenant_id: UUID, keep_id: UUID, drop_id: UUID
) -> list[str]:
    """Customers' own record of who holds an account goes along with the
    account, or the next sale would open a second customer."""
    reference = CustomerPartyReference

    def of(party_id: UUID) -> list[CustomerPartyReference]:
        return list(
            db.scalars(
                sa.select(reference)
                .where(
                    reference.tenant_id == tenant_id,
                    reference.party_system == PARTY_SYSTEM,
                    reference.party_reference == str(party_id),
                )
                .order_by(reference.id)
                .with_for_update()
            )
        )

    kept, dropped = of(keep_id), of(drop_id)
    holder = PartyReferenceRole.ACCOUNT_HOLDER.value
    both = any(r.role == holder for r in kept) and any(
        r.role == holder for r in dropped
    )
    taken = {(r.account_id, r.role) for r in kept}
    if both or any((r.account_id, r.role) in taken for r in dropped):
        raise PartyMergeRefused(BOTH_CUSTOMERS)
    for row in dropped:
        row.party_reference = str(keep_id)
    db.flush()
    return [str(row.id) for row in dropped]


def merge_portal(
    db: Session, tenant_id: UUID, keep_id: UUID, drop_id: UUID
) -> dict[str, list[str]]:
    """Party's merge hook for portal sign-in. What either was given ends: staff
    give it again to the one that stays. Returns the ids of what it changed."""
    references = _move_references(db, tenant_id, keep_id, drop_id)
    ended = [
        one
        for person_id in (keep_id, drop_id)
        for one in end_roles(
            db,
            tenant_id,
            person_id,
            "Two persons were merged",
            cause="persons_merged",
        )
        or ()
    ]
    changed = dict(
        portal_auth.merge_access(
            db, tenant_id=tenant_id, keep_id=keep_id, drop_id=drop_id
        )
        or {}
    )
    if references:
        key = "moved mod_customers.customer_party_references.party_reference"
        changed[key] = references
    if ended:
        changed["ended mod_customers.customer_portal_roles"] = ended
    return changed


def stop_for_party(db: Session, tenant_id: UUID, party_id: UUID) -> None:
    """A phone, e-mail or person changed: all marks and "may act" stop at once,
    until confirmed again."""
    ids = list(
        db.scalars(
            sa.select(CustomerContact.id).where(
                CustomerContact.tenant_id == tenant_id,
                CustomerContact.party_id == party_id,
            )
        )
    )
    if not ids:
        return
    _stop_marks(db, tenant_id, ids)
    db.execute(
        sa.update(CustomerContact)
        .where(CustomerContact.tenant_id == tenant_id, CustomerContact.id.in_(ids))
        .values(may_act=False)
    )
