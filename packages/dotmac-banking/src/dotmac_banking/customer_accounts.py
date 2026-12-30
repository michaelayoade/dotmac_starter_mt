"""The company's accounts that customers may transfer to.

One function, `accounts_for_customers`, for invoices, the portal and messages.
Nothing marked: it answers nothing, and a page offers no transfer.

Changing what customers are told is what thieves try. It is one right of its
own, asks a reason, is kept in the record's history and is told to everybody who
holds that right. The printed names are stored when the account is offered, so
renaming the account or the bank changes nothing a customer reads. The number
printed is the account's own (there is no second one to differ from it); it
changes only by its own action, which tells the same people. No message goes to
a customer from here.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from functools import partial
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.deps import authorize_party
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.message_texts import MessageText
from dotmac_kernel.models import Party, PartyRoleGrant, Tenant
from dotmac_kernel.notice_road import NoticeDeclaration, raise_notice
from dotmac_kernel.permissions import UndeclaredPermissionError
from dotmac_kernel.person_now import person_now
from dotmac_kernel.record_secrets import open_secret_of
from dotmac_kernel.web_surfaces import STAFF
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_banking.models import BankAccount, BankInstitution

RIGHT: Final = "banking.account.customer_details"
CHANGED_ACTION: Final = "banking.account.customer_details_changed"
UNTOLD_ACTION: Final = "banking.account.customer_details_untold"
UNTOLD: Final = "no administrator could be told"
_LOG: Final = logging.getLogger(__name__)

NOBODY_TOLD: Final = (
    "No administrator would be told of this change. Switch the message on, and "
    "make sure an administrator may change where customers pay and receives it."
)

NOTICE: Final = NoticeDeclaration(
    "banking.customer_account_changed",
    "Where customers pay was changed",
    ("account", "what", "old_end", "new_end", "by", "why"),
    audiences=("administrators",),
    outside=(),
    channels=("screen", "email"),
    sample={
        "account": "Main account",
        "what": "offered to customers",
        "old_end": "none",
        "new_end": "0000",
        "by": "A colleague",
        "why": "New account",
    },
)
TEXT: Final = MessageText(
    NOTICE.code,
    "Where customers pay was changed: {account}",
    "{account}: {what}. Number ending before: {old_end}; now: {new_end}. By {by}. "
    "Reason: {why}. If nobody you know did this, take the account off and tell "
    "the bank.",
)
TEXTS: Final = (TEXT, replace(TEXT, channel="screen"))


@dataclass(frozen=True)
class CustomerAccount:
    """One account as a customer reads it."""

    account_code: str
    currency: str
    bank_name: str
    account_name: str
    number: str
    routing_code: str | None


def accounts_for_customers(
    db: Session, tenant_id: UUID, currency: str
) -> tuple[CustomerAccount, ...]:
    """The accounts of ``currency`` customers may transfer to; none, nothing."""
    rows = db.scalars(
        select(BankAccount)
        .where(
            BankAccount.tenant_id == tenant_id,
            BankAccount.currency_code == currency,
            BankAccount.shown_on_invoices.is_(True),
            BankAccount.is_private.is_(False),
            BankAccount.holds == "our_money",
            BankAccount.status == "active",
        )
        .order_by(BankAccount.account_code)
    )
    found = []
    for row in rows:
        number = open_secret_of(row, "number_secret_sealed")
        if not number or not row.printed_account_name or not row.printed_bank_name:
            continue
        found.append(
            CustomerAccount(
                account_code=row.account_code,
                currency=row.currency_code,
                bank_name=row.printed_bank_name,
                account_name=row.printed_account_name,
                number=number,
                routing_code=row.printed_routing_code,
            )
        )
    return tuple(found)


def _administrators(db: Session, tenant_id: UUID) -> list[UUID]:
    """Everybody who holds the right, as they are now."""
    tenant = db.get(Tenant, tenant_id)
    granted = db.scalars(
        select(PartyRoleGrant.party_id)
        .join(Party, Party.id == PartyRoleGrant.party_id)
        .where(Party.tenant_id == tenant_id)
        .distinct()
    ).all()
    found = []
    for person in granted:
        who = person_now(db, tenant_id, person, STAFF)
        if who is None or tenant is None:
            continue
        try:
            if authorize_party(db, tenant=tenant, party=who, code=RIGHT):
                found.append(person)
        except UndeclaredPermissionError:
            return []
    return found


def tell_administrators(
    db: Session,
    row: BankAccount,
    *,
    what: str,
    old_end: str | None,
    new_end: str | None,
    reason: str,
    actor_id: str,
    now: datetime | None = None,
) -> None:
    """In the same save as the change. It reaches at least one administrator, or
    it raises: a message switched off, opted out of, or with nobody to read it
    warns nobody. The caller refuses then, except when taking away."""
    now = now or datetime.now(UTC)
    actor = db.get(Party, UUID(actor_id)) if _is_id(actor_id) else None
    made = raise_notice(
        db,
        row.tenant_id,
        NOTICE.code,
        key=f"customer_account:{row.id}:{now.isoformat()}",
        values={
            "account": row.account_name,
            "what": what,
            "old_end": old_end or "none",
            "new_end": new_end or "none",
            "by": actor_id if actor is None else actor.display_name,
            "why": reason,
        },
        audiences={"administrators": _administrators(db, row.tenant_id)},
        now=now,
    )
    if not made:
        raise ConflictError(NOBODY_TOLD, code="blocked")


def _is_id(value: str) -> bool:
    try:
        UUID(value)
    except ValueError:
        return False
    return True


def _printed(row: BankAccount) -> dict[str, str | None]:
    return {
        "offered": str(bool(row.shown_on_invoices)),
        "account_name": row.printed_account_name,
        "bank_name": row.printed_bank_name,
        "routing_code": row.printed_routing_code,
        "number_ends": row.number_end,
    }


def _account(db: Session, tenant_id: UUID, account_id: UUID) -> BankAccount:
    row = db.get(BankAccount, account_id, with_for_update=True)
    if row is None or row.tenant_id != tenant_id:
        raise ConflictError("There is no account like this.", code="blocked")
    return row


def _set(
    db: Session,
    row: BankAccount,
    *,
    offered: bool,
    names: tuple[str | None, str | None, str | None],
    what: str,
    reason: str,
    actor_id: str,
) -> None:
    from dotmac_banking.account_changes import changing_customer_details

    old = _printed(row)
    old_end = row.number_end if row.shown_on_invoices else None
    # a change nobody can be told of is undone here, whoever calls
    with db.begin_nested():
        with changing_customer_details():
            row.shown_on_invoices = offered
            (
                row.printed_account_name,
                row.printed_bank_name,
                row.printed_routing_code,
            ) = names
            db.flush()
        write_audit_event(
            db,
            tenant_id=row.tenant_id,
            actor_type="user",
            actor_id=actor_id,
            action=CHANGED_ACTION,
            entity_type="bank_account",
            entity_id=str(row.id),
            details={"old": old, "new": _printed(row), "reason": reason},
        )
        tell = partial(
            tell_administrators,
            db,
            row,
            what=what,
            old_end=old_end,
            new_end=row.number_end if offered else None,
            reason=reason,
            actor_id=actor_id,
        )
        if offered:
            tell()
            return
        # taking away is the safe direction: never refused, and it says so
        try:
            with db.begin_nested():
                tell()
        except Exception:
            _LOG.warning("stopped offering account %s: %s", row.id, UNTOLD)
            write_audit_event(
                db,
                tenant_id=row.tenant_id,
                actor_type="user",
                actor_id=actor_id,
                action=UNTOLD_ACTION,
                entity_type="bank_account",
                entity_id=str(row.id),
                details={"reason": reason, "notice": UNTOLD},
            )


def offer_to_customers(
    db: Session,
    *,
    tenant_id: UUID,
    account_id: UUID,
    account_name: str,
    bank_name: str,
    routing_code: str,
    reason: str,
    actor_id: str,
) -> None:
    """Also how the printed words of an offered account are changed."""
    why = reason.strip()
    name, bank = account_name.strip(), bank_name.strip()
    if not name or not bank or not why:
        raise ConflictError("Give the printed names and why.", code="blocked")
    row = _account(db, tenant_id, account_id)
    if row.is_private or str(row.status) != "active":
        raise ConflictError(
            "Only an open account that is not private is offered.", code="blocked"
        )
    if row.holds != "our_money":
        raise ConflictError("A card account takes no payments.", code="blocked")
    if not open_secret_of(row, "number_secret_sealed"):
        raise ConflictError("Set the account number first.", code="blocked")
    _set(
        db,
        row,
        offered=True,
        names=(name, bank, routing_code.strip() or None),
        what="offered to customers",
        reason=why,
        actor_id=actor_id,
    )


def stop_offering(
    db: Session, *, tenant_id: UUID, account_id: UUID, reason: str, actor_id: str
) -> None:
    why = reason.strip()
    if not why:
        raise ConflictError("Say why.", code="blocked")
    row = _account(db, tenant_id, account_id)
    if not row.shown_on_invoices:
        raise ConflictError("Customers are not told this account.", code="blocked")
    _set(
        db,
        row,
        offered=False,
        names=(None, None, None),
        what="no longer offered to customers",
        reason=why,
        actor_id=actor_id,
    )


def offer_action(
    ctx: ListContext, record_id: UUID | str, values: Mapping[str, Any]
) -> None:
    offer_to_customers(
        ctx.db,
        tenant_id=ctx.tenant_id,
        account_id=UUID(str(record_id)),
        account_name=str(values.get("name_read") or ""),
        bank_name=str(values.get("bank_read") or ""),
        routing_code=str(values.get("code_read") or ""),
        reason=str(values.get("why") or ""),
        actor_id=ctx.actor_id,
    )


def stop_action(
    ctx: ListContext, record_id: UUID | str, values: Mapping[str, Any]
) -> None:
    stop_offering(
        ctx.db,
        tenant_id=ctx.tenant_id,
        account_id=UUID(str(record_id)),
        reason=str(values.get("why") or ""),
        actor_id=ctx.actor_id,
    )


def offer_opens_with(ctx: Any, record_id: Any) -> dict[str, Any]:
    """What is printed now, else the account's and bank's own names."""
    row = ctx.db.get(BankAccount, UUID(str(record_id)))
    if row is None or row.tenant_id != ctx.tenant_id:
        # every question, or the kernel refuses the opening
        return dict.fromkeys(("name_read", "bank_read", "code_read", "why"), "")
    bank = ctx.db.get(BankInstitution, row.institution_id)
    return {
        "name_read": row.printed_account_name or row.account_name,
        "bank_read": row.printed_bank_name or (bank.name if bank else ""),
        "code_read": row.printed_routing_code
        or (bank.clearing_code if bank else "")
        or "",
        "why": "",
    }


__all__ = [
    "CHANGED_ACTION",
    "NOTICE",
    "RIGHT",
    "UNTOLD_ACTION",
    "TEXT",
    "TEXTS",
    "CustomerAccount",
    "accounts_for_customers",
    "offer_action",
    "offer_opens_with",
    "offer_to_customers",
    "stop_action",
    "stop_offering",
    "tell_administrators",
]
