"""Whose an account without a customer is: its name put right, or the customer
it gets. What was invoiced keeps what it said: every invoice holds its own."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from datetime import tzinfo
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import active_contributions
from dotmac_kernel.display import company_zone
from dotmac_kernel.settings_resolver import resolve
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from dotmac_billing import models
from dotmac_billing.account_closing import _account
from dotmac_billing.account_gift import AccountGift
from dotmac_billing.errors import BillingRuleViolation

#: The partner that names the customers of accounts (the customers link).
ACCOUNT_NAMES_POINT: Final = "billing.account_names"


def customer_names(
    db: Any, tenant_id: UUID, customer_ids: set[UUID]
) -> dict[UUID, tuple[str, str]]:
    """``{id: (name, number)}``; nothing where customers is not composed."""
    for entry in active_contributions(ACCOUNT_NAMES_POINT):
        if (partner := getattr(entry, "target", None)) is not None and customer_ids:
            return partner.of(db, tenant_id, customer_ids)
    return {}


def customer_name(db: Any, tenant_id: UUID, customer_id: UUID | None) -> str:
    """One customer's name; empty where nobody can say it."""
    ids = {customer_id} if customer_id else set()
    return customer_names(db, tenant_id, ids).get(customer_id, ("", ""))[0]


def accounts_in_words(
    db: Any, tenant_id: UUID, ids: Iterable[UUID], *, holder: bool = True
) -> dict[UUID, str]:
    """What a person calls each account: the customer's number and name, else
    the holder's name, else the reference; the currency; and what tells it from
    another that would read the same. The reference itself is for search and
    files. Never read back as a key.

    ``holder=False``, for who may not read billing accounts: the currency and
    the account's own number, and nothing of whose it is."""
    account = models.BillingAccount
    read = select(
        account.id,
        account.customer_id,
        account.holder_name,
        account.currency,
        account.external_account_ref,
        account.created_at,
    ).where(account.tenant_id == tenant_id)
    asked = db.execute(read.where(account.id.in_(tuple(ids)))).all()
    customers = {row.customer_id for row in asked if row.customer_id}
    holders = {
        row.holder_name for row in asked if not row.customer_id and row.holder_name
    }
    # all of the same holder, closed ones too: what is said of an account must
    # not depend on which others are on the screen
    kin = db.execute(
        read.where(
            or_(
                account.customer_id.in_(customers),
                and_(account.customer_id.is_(None), account.holder_name.in_(holders)),
            )
        )
    ).all()
    names = customer_names(db, tenant_id, customers)
    return _words(asked, kin, names, company_zone(db, tenant_id), holder=holder)


def _words(
    asked: Iterable[Any],
    kin: Iterable[Any],
    names: dict[UUID, tuple[str, str]],
    zone: tzinfo,
    *,
    holder: bool = True,
) -> dict[UUID, str]:
    every = {row.id: row for row in (*kin, *asked)}
    # a customer's accounts of one currency, in the order they were opened
    opened: dict[tuple[UUID, str], list[UUID]] = {}
    for row in sorted(every.values(), key=lambda x: (x.created_at, str(x.id))):
        if row.customer_id:
            opened.setdefault((row.customer_id, row.currency), []).append(row.id)

    def who(row: Any) -> str:
        if named := names.get(row.customer_id):
            return f"{named[1]} {named[0]}"
        return row.holder_name or row.external_account_ref

    def dated(row: Any) -> str:
        day = row.created_at.astimezone(zone).date().isoformat()
        said = f"{row.currency}, opened {day}"
        return f"{who(row)} ({said}" if holder else said

    # of no customer: two people may share a name and a day
    alike = Counter(dated(row) for row in every.values() if not row.customer_id)
    said: dict[UUID, str] = {}
    for row in asked:
        if row.customer_id:
            same = opened[(row.customer_id, row.currency)]
            number = f", account {same.index(row.id) + 1}"
            if not holder:
                said[row.id] = f"{row.currency}{number}"
                continue
            number = number if len(same) > 1 else ""
            said[row.id] = f"{who(row)} ({row.currency}{number})"
        else:
            text = dated(row)
            code = f", {str(row.id)[-4:]}" if alike[text] > 1 else ""
            said[row.id] = f"{text}{code})" if holder else f"{text}{code}"
    return said


def account_in_words(db: Any, tenant_id: UUID, account_id: UUID) -> str:
    """``accounts_in_words`` of one account."""
    return accounts_in_words(db, tenant_id, (account_id,)).get(account_id, "")


def customers_matching(tenant_id: UUID, wanted: str) -> Any:
    """A query of the ids of customers whose number or name holds ``wanted``;
    None where customers is not composed."""
    for entry in active_contributions(ACCOUNT_NAMES_POINT):
        if (partner := getattr(entry, "target", None)) is not None:
            return partner.matching(tenant_id, wanted)
    return None


def refusal(db: Session, tenant_id: Any, account: Any, customer_id: Any) -> str:
    """Why this account can't be this customer's; empty: it can."""
    # late: opening accounts reaches the commands, which reach this file
    from dotmac_billing.accounts import SEVERAL_ACCOUNTS

    if account.customer_id is not None:
        return "The account has a customer."
    if customer_id not in customer_names(db, tenant_id, {customer_id}):
        return "That customer is not there."
    theirs = models.BillingAccount
    open_one = db.scalar(
        select(theirs.id)
        .where(
            theirs.tenant_id == tenant_id,
            theirs.customer_id == customer_id,
            theirs.closed_on.is_(None),
        )
        .limit(1)
    )
    if open_one and not resolve(db, SEVERAL_ACCOUNTS, tenant_id=tenant_id):
        return "This customer already has an account."
    document, event = models.BillingDocument, models.DocumentEvent
    voided = select(event.id).where(
        event.tenant_id == tenant_id,
        event.document_id == document.id,
        event.event_kind == "voided",
    )
    if db.scalar(
        select(document.id)
        .where(
            document.tenant_id == tenant_id,
            document.billing_account_id == account.id,
            document.issued_at.is_(None),
            ~voided.exists(),
        )
        .limit(1)
    ):
        # made before the gift and issued after, it would count as old: owed,
        # never shown and never sent
        return "A document is prepared on this account: issue or void it first."
    return ""


def give_customer(db: Session, scope: TenantScope, value: Any) -> Any:
    account = _account(db, scope, value.billing_account_id)
    if said := refusal(db, scope.tenant_id, account, value.customer_id):
        raise BillingRuleViolation("account_customer", said)
    # the gift first: the database sets a customer only with an open one
    db.add(
        AccountGift(
            tenant_id=scope.tenant_id,
            billing_account_id=account.id,
            customer_id=value.customer_id,
            holder_name=account.holder_name,
            holder_address=account.holder_address,
            sees_earlier=value.sees_earlier,
            given_by=value.by,
        )
    )
    db.flush()
    account.customer_id = value.customer_id
    account.holder_name = account.holder_address = None
    db.flush()
    return account


def correct_holder(db: Session, scope: TenantScope, value: Any) -> Any:
    account = _account(db, scope, value.billing_account_id)
    if account.customer_id is not None:
        raise BillingRuleViolation("account_holder", "the account has a customer")
    if not value.holder_name.strip():
        raise BillingRuleViolation("account_holder", "a name is needed")
    account.holder_name = value.holder_name.strip()
    account.holder_address = (value.holder_address or "").strip() or None
    db.flush()
    return account


def composed() -> bool:
    """Whether customers is composed with billing."""
    return any(active_contributions(ACCOUNT_NAMES_POINT))
