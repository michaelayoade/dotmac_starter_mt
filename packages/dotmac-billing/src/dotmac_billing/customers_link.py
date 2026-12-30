"""Billing with customers: the accounts on a customer's page and "Open billing
account" there, the customers' names, and what a portal account reaches. Runs
exactly when both run.

What this module says of a customer on their timeline (``customers.timeline``):
its own tables, one account, newest first.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_customers import accounts_seen
from dotmac_customers.points import PORTAL_KEPT_POINT
from dotmac_customers.timeline import TIMELINE_POINT, Account, Moment, Source, money
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.records import RelationSpec
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import func, literal, select, union_all
from sqlalchemy.orm import Session, aliased

from dotmac_billing import models, money_back
from dotmac_billing.account_gift import AccountGift, hidden_from
from dotmac_billing.bounce_rows import bounce_stands
from dotmac_billing.declared import ACCOUNT_NAMES_POINT


def _invoices(db: Session, a: Account, limit: int, offset: int) -> Sequence[Moment]:
    document, account = models.BillingDocument, models.BillingAccount
    rows = db.execute(
        select(
            document.id,
            document.issued_at,
            document.document_number,
            document.document_kind,
            document.currency,
            document.grand_total,
        )
        .join(
            account,
            (account.tenant_id == document.tenant_id)
            & (account.id == document.billing_account_id),
        )
        .where(
            account.tenant_id == a.tenant_id,
            account.customer_id == a.id,
            document.issued_at.is_not(None),
        )
        .order_by(document.issued_at.desc(), document.id.desc())
        .limit(limit)
        .offset(offset)
    )
    return tuple(
        Moment(
            str(key),
            when,
            f"{number or 'No number'}, {money(currency, total)}",
            sort.replace("_", " ").capitalize(),
        )
        for key, when, number, sort, currency, total in rows
    )


def _payments(db: Session, a: Account, limit: int, offset: int) -> Sequence[Moment]:
    payment, account = models.ConfirmedSettlement, models.BillingAccount
    gone = models.BouncedMoney
    bounced = (
        select(gone.id)
        .where(
            gone.tenant_id == payment.tenant_id,
            gone.settlement_id == payment.id,
            bounce_stands(),
        )
        .exists()
    )
    rows = db.execute(
        select(
            payment.id,
            payment.occurred_at,
            payment.currency,
            payment.amount,
            bounced,
        )
        .join(
            account,
            (account.tenant_id == payment.tenant_id)
            & (account.id == payment.billing_account_id),
        )
        .where(account.tenant_id == a.tenant_id, account.customer_id == a.id)
        .order_by(payment.occurred_at.desc(), payment.id.desc())
        .limit(limit)
        .offset(offset)
    )
    return tuple(
        Moment(
            str(key),
            when,
            money(currency, amount),
            _came_in(db, a, key) if back else "Received",
        )
        for key, when, currency, amount, back in rows
    )


def _came_in(db: Session, a: Account, payment_id: UUID) -> str:
    """Of a payment with a bounce: whether any of it still counts."""
    payment = db.get_one(models.ConfirmedSettlement, payment_id)
    left = money_back.left_after_bounce(db, TenantScope(a.tenant_id), payment)
    return "Part bounced" if left > 0 else "Bounced"


def _money_back(db: Session, a: Account, limit: int, offset: int) -> Sequence[Moment]:
    """Money that went back and still stands as gone: given back, or credit paid
    back that the bank has not returned. A request to pay back has sent nothing
    yet, and a bounce is said on the payment's own line."""
    group, account = models.PostingGroup, models.BillingAccount
    effect, kept = models.AllocationEffect, models.PayBackPosting
    bounce, undone = models.BouncedMoney, aliased(models.PostingGroup)
    standing = ~(
        select(undone.id)
        .where(
            undone.tenant_id == group.tenant_id,
            undone.reverses_group_id == group.id,
        )
        .exists()
    )
    of_account = (account.tenant_id == group.tenant_id) & (
        account.id == group.billing_account_id
    )
    theirs = (account.tenant_id == a.tenant_id, account.customer_id == a.id)
    given = (
        select(
            group.id.label("id"),
            group.occurred_at.label("at"),
            effect.settlement_id.label("payment"),
            group.currency.label("currency"),
            func.sum(effect.amount_delta).label("amount"),
            literal("Given back").label("said"),
        )
        .select_from(group)
        .join(account, of_account)
        .join(
            effect,
            (effect.tenant_id == group.tenant_id)
            & (effect.posting_group_id == group.id),
        )
        .where(
            *theirs,
            group.group_kind == "refund",
            effect.effect_kind == "refund",
            standing,
            ~select(kept.id)
            .where(kept.tenant_id == group.tenant_id, kept.posting_group_id == group.id)
            .exists(),
            ~select(bounce.id)
            .where(
                bounce.tenant_id == group.tenant_id,
                bounce.settlement_id == effect.settlement_id,
                bounce.recorded_at == group.occurred_at,
            )
            .exists(),
        )
        .group_by(group.id, group.occurred_at, effect.settlement_id, group.currency)
    )
    sent = (
        select(
            group.id,
            group.occurred_at,
            kept.settlement_id,
            group.currency,
            kept.amount,
            literal("Paid back"),
        )
        .select_from(group)
        .join(account, of_account)
        .join(
            kept,
            (kept.tenant_id == group.tenant_id) & (kept.posting_group_id == group.id),
        )
        .where(*theirs, kept.what == "paid", standing)
    )
    both = union_all(given, sent).subquery()
    rows = db.execute(
        select(both)
        .order_by(both.c.at.desc(), both.c.id.desc())
        .limit(limit)
        .offset(offset)
    )
    return tuple(
        Moment(str(payment), when, money(currency, amount), said, line=str(key))
        for key, when, payment, currency, amount, said in rows
    )


def _voided(db: Session, a: Account, limit: int, offset: int) -> Sequence[Moment]:
    """An issued document made void, on the day it was. The reason stays there."""
    event, account = models.DocumentEvent, models.BillingAccount
    document = models.BillingDocument
    rows = db.execute(
        select(
            document.id,
            event.occurred_at,
            document.document_number,
            document.document_kind,
            document.currency,
            document.grand_total,
        )
        .join(
            document,
            (document.tenant_id == event.tenant_id)
            & (document.id == event.document_id),
        )
        .join(
            account,
            (account.tenant_id == document.tenant_id)
            & (account.id == document.billing_account_id),
        )
        .where(
            account.tenant_id == a.tenant_id,
            account.customer_id == a.id,
            event.event_kind == "voided",
            document.issued_at.is_not(None),
        )
        .order_by(event.occurred_at.desc(), event.id.desc())
        .limit(limit)
        .offset(offset)
    )
    return tuple(
        Moment(
            str(key),
            when,
            f"{number or 'No number'}, {money(currency, total)}",
            f"{sort.replace('_', ' ').capitalize()} voided",
            line=f"{key}:void",
        )
        for key, when, number, sort, currency, total in rows
    )


INVOICES: Final = Source("billing.invoices", "billing_invoice", "Invoice", _invoices)
PAYMENTS: Final = Source("billing.payments", "billing_payment", "Payment", _payments)

MONEY_BACK: Final = Source(
    "billing.money_back", "billing_payment", "Money back", _money_back
)
VOIDED: Final = Source("billing.voided", "billing_invoice", "Invoice", _voided)


#: The keys to customers' tables below are by this prerequisite.
CUSTOMER_CATALOG: Final = "customer_catalog.v1"

_table: Any = models.BillingAccount.__table__
# The key bi_0025 adds; said here, where the customers module is composed.
_table.append_constraint(
    sa.ForeignKeyConstraint(
        ["tenant_id", "customer_id"],
        [
            "mod_customers.customer_accounts.tenant_id",
            "mod_customers.customer_accounts.id",
        ],
        name="fk_billing_accounts_customer",
    )
)


def _word(code: str, english: str) -> LocalizedText:
    return LocalizedText(f"billing.account.{code}", english)


class _Names:
    def of(
        self, db: Any, tenant_id: UUID, customer_ids: set[UUID]
    ) -> dict[UUID, tuple[str, str]]:
        seen = accounts_seen(tenant_id).subquery()
        rows = db.execute(
            sa.select(seen.c.id, seen.c.name, seen.c.number).where(
                seen.c.id.in_(customer_ids)
            )
        )
        return {row_id: (str(name), str(number)) for row_id, name, number in rows}

    def matching(self, tenant_id: UUID, wanted: str) -> Any:
        seen = accounts_seen(tenant_id).subquery()
        return sa.select(seen.c.id).where(
            sa.or_(
                seen.c.number.icontains(wanted, autoescape=True),
                seen.c.name.icontains(wanted, autoescape=True),
            ),
        )


def _accounts_of_customers(accounts: Any) -> Any:
    """What billing keeps for the customers reached: their billing accounts,
    invoices and payments, or, where only from a moment on, the invoices and
    payments since then. A moment is the customer's own (a reseller's) or the
    day the account was given to them without what was on it before; the
    account itself is theirs then too (it is where they pay and add money)."""
    account = models.BillingAccount
    document = models.BillingDocument
    payment = models.ConfirmedSettlement
    gift = AccountGift
    narrowed = sa.and_(
        gift.billing_account_id == account.id,
        gift.tenant_id == account.tenant_id,
        gift.taken_back_at.is_(None),
        gift.sees_earlier.is_(False),
    )
    theirs = account.customer_id.in_(
        sa.select(accounts.c.id).where(accounts.c.since.is_(None))
    )
    whole = sa.select(account.id).where(
        theirs, ~sa.select(gift.id).where(narrowed).exists()
    )
    kept = [sa.select(account.id).where(theirs)]
    for row in (document, payment):
        kept.append(sa.select(row.id).where(row.billing_account_id.in_(whole)))
        # saved since the gift, whatever day is written on it
        kept.append(
            sa.select(row.id)
            .join(account, account.id == row.billing_account_id)
            .join(gift, narrowed)
            .where(theirs, row.created_at >= gift.given_at)
        )
    for row, at in ((document, document.issued_at), (payment, payment.occurred_at)):
        kept.append(
            sa.select(row.id)
            .join(account, account.id == row.billing_account_id)
            .join(accounts, accounts.c.id == account.customer_id)
            .where(
                at >= accounts.c.since,
                ~hidden_from(row.created_at, account.tenant_id, account.id),
            )
        )
    return tuple(kept)


module = ModuleManifest(
    code="billing_customers",
    version="0.1.0",
    joins=("billing", "customers"),
    effects=("none",),
    contributions=(
        Contribution(ACCOUNT_NAMES_POINT, Partner("customers", _Names())),
        # Invoices and payments are kept under billing accounts, so a portal
        # account reaches those of its customers too.
        Contribution(
            PORTAL_KEPT_POINT, Partner("billing.accounts", _accounts_of_customers)
        ),
        Contribution(TIMELINE_POINT, Partner("billing.invoices", INVOICES)),
        Contribution(TIMELINE_POINT, Partner("billing.payments", PAYMENTS)),
        Contribution(TIMELINE_POINT, Partner("billing.money_back", MONEY_BACK)),
        Contribution(TIMELINE_POINT, Partner("billing.voided", VOIDED)),
    ),
    # On the customer's page: the customer's accounts, and "Open billing
    # account" for whoever may open one.
    relations=(
        RelationSpec(
            key="billing_accounts",
            label=_word("of_customer", "Billing accounts"),
            of="customer",
            list_code="billing.account",
            filter="customer_id",
        ),
    ),
)

__all__ = ["module"]
