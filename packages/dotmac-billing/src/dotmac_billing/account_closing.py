"""Closing a billing account and opening it again. Nothing is written off and
nothing is removed: an account with anything left on it is refused, and each
thing is named."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, Final, cast
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.display import company_zone
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from dotmac_billing import models
from dotmac_billing.engine import EffectLane
from dotmac_billing.errors import BillingRuleViolation
from dotmac_billing.open_amount import open_amount
from dotmac_billing.open_work import not_invoiced, still_asked

#: ``Partner(name, holds)``: ``holds.holds(db, tenant_id, account_id)`` names, in
#: words, what a module still keeps running on a billing account.
ACCOUNT_HOLDS_POINT: Final = "billing.account_holds"

_S: Final = models.SCHEMA
_OPEN_INVOICES: Final = text(
    f"SELECT d.document_number FROM {_S}.documents d"  # noqa: S608 - own schema and literals; values are bound
    " WHERE d.tenant_id = :tenant_id AND d.billing_account_id = :account"
    " AND d.document_kind = 'invoice' AND d.lifecycle = 'issued'"
    f" AND {open_amount()} > 0 ORDER BY d.issued_at, d.id"
)
_UNISSUED_CREDITS: Final = text(
    f"SELECT i.document_number FROM {_S}.documents c"  # noqa: S608 - own schema and literals; values are bound
    f" JOIN {_S}.documents i ON i.tenant_id = c.tenant_id"
    " AND i.id = c.credits_document_id"
    " WHERE c.tenant_id = :tenant_id AND c.billing_account_id = :account"
    " AND c.document_kind = 'credit_note' AND c.lifecycle = 'draft'"
    " ORDER BY c.id"
)


def _sum(db: Session, column: Any, *where: Any) -> Decimal:
    return Decimal(
        db.scalar(select(func.coalesce(func.sum(column), 0)).where(*where)) or 0
    )


#: Asked to be paid back and neither paid nor cancelled: the money has left the
#: balance and is still owed to the customer.
_ASKED_BACK: Final = text(
    f"SELECT coalesce(sum(p.amount), 0) FROM {_S}.pay_back_postings p"  # noqa: S608 - own schema and literals; values are bound
    " WHERE p.tenant_id = :tenant_id AND p.billing_account_id = :account"
    f" AND {still_asked('p')}"
)
#: Charges accepted and on no invoice.
_UNBILLED: Final = text(
    f"SELECT count(*) FROM {_S}.rated_obligations o"  # noqa: S608 - own schema and literals; values are bound
    " WHERE o.tenant_id = :tenant_id AND o.billing_account_id = :account"
    f" AND {not_invoiced('o')}"
)


def obstacles(db: Session, tenant_id: UUID, account: Any) -> tuple[str, ...]:
    """Everything that keeps this account open, each in words. Reads only."""
    bound = {"tenant_id": tenant_id, "account": account.id}
    said = [f"invoice {n} is not paid" for n in db.scalars(_OPEN_INVOICES, bound)]
    said += [
        f"a credit note for invoice {n} is not issued"
        for n in db.scalars(_UNISSUED_CREDITS, bound)
    ]
    effect = models.PostingEffect
    unit = Decimal(1).scaleb(-account.minor_units)

    def money(amount: Decimal) -> str:
        return f"{account.currency} {amount.quantize(unit):,}"

    for lane, word in (
        (EffectLane.AVAILABLE_CREDIT, "unused money"),
        (EffectLane.PREPAID_FUNDING, "prepaid balance"),
    ):
        left = _sum(
            db,
            effect.amount_delta,
            effect.tenant_id == tenant_id,
            effect.billing_account_id == account.id,
            effect.lane == lane.value,
        )
        if left != 0:
            said.append(f"{word} of {money(left)}")
    if owed := Decimal(db.scalar(_ASKED_BACK, bound) or 0):
        said.append(f"money of {money(owed)} is still to be paid back")
    if db.scalar(_UNBILLED, bound):
        said.append("a charge is not invoiced yet")
    credit = models.NonCashCreditEffect
    goodwill = _sum(
        db,
        credit.availability_delta,
        credit.tenant_id == tenant_id,
        credit.billing_account_id == account.id,
    )
    if goodwill > 0:
        said.append(f"unused goodwill of {money(goodwill)}")
    try:
        entries = active_contributions(ACCOUNT_HOLDS_POINT)
    except ContributionError:  # nothing is composed
        entries = ()
    for entry in entries:
        said += cast(Any, entry).target.holds(db, tenant_id, account.id)
    return tuple(said)


def last_invoice_day(db: Session, tenant_id: UUID, account_id: UUID) -> date | None:
    """An account is not closed as of a day before its last invoice."""
    document = models.BillingDocument
    found = db.scalar(
        select(func.max(document.issued_at)).where(
            document.tenant_id == tenant_id,
            document.billing_account_id == account_id,
            document.document_kind == "invoice",
        )
    )
    if found is None:
        return None
    return found.astimezone(company_zone(db, tenant_id)).date()


def account_is_closed(db: Session, tenant_id: UUID, account_id: UUID) -> bool:
    """For whoever would sell something on the account."""
    account = models.BillingAccount
    return (
        db.scalar(
            select(account.closed_on).where(
                account.tenant_id == tenant_id, account.id == account_id
            )
        )
        is not None
    )


def closed_why(db: Session, tenant_id: UUID, account_id: UUID) -> str:
    """For another module's check: "" while the account takes something new."""
    closed = account_is_closed(db, tenant_id, account_id)
    return "the account is closed" if closed else ""


def today(db: Session, tenant_id: UUID) -> date:
    return datetime.now(UTC).astimezone(company_zone(db, tenant_id)).date()


def _account(db: Session, scope: TenantScope, account_id: UUID) -> Any:
    account = models.BillingAccount
    found = db.scalar(
        select(account)
        .where(account.tenant_id == scope.tenant_id, account.id == account_id)
        .with_for_update()
    )
    if found is None:
        raise BillingRuleViolation("record_missing", "the account is not there")
    return found


def close_account(db: Session, scope: TenantScope, value: Any) -> Any:
    account = _account(db, scope, value.billing_account_id)
    if account.closed_on is not None:
        raise BillingRuleViolation("account_closed", "the account is closed")
    if value.day > today(db, scope.tenant_id):
        raise BillingRuleViolation("account_close_day", "that day is still to come")
    last = last_invoice_day(db, scope.tenant_id, account.id)
    if last is not None and value.day < last:
        raise BillingRuleViolation(
            "account_close_day", "it was invoiced after that day"
        )
    if found := obstacles(db, scope.tenant_id, account):
        raise BillingRuleViolation("account_not_clear", "; ".join(found))
    account.closed_on, account.closed_reason = value.day, value.reason
    db.flush()
    return account


def reopen_account(db: Session, scope: TenantScope, value: Any) -> Any:
    account = _account(db, scope, value.billing_account_id)
    if account.closed_on is None:
        raise BillingRuleViolation("account_not_closed", "the account is open")
    account.closed_on = account.closed_reason = None
    db.flush()
    return account
