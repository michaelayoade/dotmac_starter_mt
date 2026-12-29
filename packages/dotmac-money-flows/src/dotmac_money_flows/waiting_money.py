"""What is waiting for money on an account, as it is shown.

The charges themselves hold no amount: the module that asked says what each is,
for which days and how much, as it stands now. This keeps those words and
figures beside the charge, so that a list and a total can be drawn. Nothing here
decides money. The money run keeps it; a charge that stops waiting takes its row
with it, in the same save (the database, mf_0005). Nothing here is a debt: a
prepaid account never has one.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Any, Final
from uuid import UUID, uuid4

import sqlalchemy as sa
from dotmac_billing import (
    DocumentsRefused,
    customer_of_account,
    tell_short,
)
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.display import company_day
from dotmac_kernel.doctype import choice, reference
from dotmac_kernel.models import Base, Tenant
from dotmac_kernel.money import Money
from dotmac_kernel.party_held import ignored, says
from sqlalchemy import select
from sqlalchemy.orm import Mapped, Session, mapped_column

from dotmac_money_flows import funded_charge as flows
from dotmac_money_flows import waiting
from dotmac_money_flows.charging import (
    account_first,
    charge_of,
    charge_ports,
)
from dotmac_money_flows.contracts import FundedChargeState
from dotmac_money_flows.models import SCHEMA, FundedChargeInstance
from dotmac_money_flows.period_port import paid_ahead

TABLE: Final = "money_waiting"
_CUSTOMER: Final = "customer:"


class WaitingState(StrEnum):
    waiting = "waiting"
    #: Staff stopped asking; it leaves the list as the task runs.
    stopping = "stopping"


class MoneyWaiting(Base):
    """One waiting charge, as the account and its customer are shown it."""

    __tablename__ = TABLE
    __table_args__ = (
        sa.UniqueConstraint("tenant_id", "id", name="uq_money_waiting_tenant_id_id"),
        sa.UniqueConstraint("tenant_id", "charge_ref", name="uq_money_waiting_charge"),
        {"schema": SCHEMA},
    )

    id: Mapped[UUID] = mapped_column(sa.Uuid(), primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(
        sa.Uuid(),
        sa.ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"),
        nullable=False,
    )
    charge_ref: Mapped[str] = mapped_column(sa.String(1024), nullable=False)
    billing_account_id: Mapped[UUID] = mapped_column(sa.Uuid(), nullable=False)
    #: Whose account it is; empty where the account belongs to no customer.
    customer_id: Mapped[UUID | None] = mapped_column(sa.Uuid(), nullable=True)
    description: Mapped[str] = mapped_column(sa.String(255), nullable=False)
    #: The first and the last day it is for; empty: from the day it is paid.
    from_day: Mapped[date | None] = mapped_column(sa.Date(), nullable=True)
    to_day: Mapped[date | None] = mapped_column(sa.Date(), nullable=True)
    amount: Mapped[Decimal] = mapped_column(
        sa.Numeric(20, 6), nullable=False, info={"copy_of": "charge_ref"}
    )
    currency: Mapped[str] = mapped_column(sa.String(3), nullable=False)
    since: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), nullable=False)
    status: Mapped[WaitingState] = choice(
        "Status", WaitingState, default=WaitingState.waiting
    )


def _customer_of(db: Session, scope: TenantScope, account_id: UUID) -> UUID | None:
    return customer_of_account(db, scope=scope, account_id=account_id)


def not_waiting(db: Session, tenant_id: UUID, charge_ref: str) -> None:
    """A paid charge stays pending until its invoice; its row goes with the
    payment."""
    for held in db.scalars(
        select(MoneyWaiting).where(
            MoneyWaiting.tenant_id == tenant_id,
            MoneyWaiting.charge_ref == charge_ref,
        )
    ).all():
        db.delete(held)


def drop_settled(db: Session, tenant_id: UUID) -> None:
    """Rows whose charge is no longer pending, whatever the account."""
    still = sa.exists().where(
        FundedChargeInstance.tenant_id == tenant_id,
        FundedChargeInstance.charge_ref == MoneyWaiting.charge_ref,
        # a paid one stays listed only while it is short (`show_short`)
        FundedChargeInstance.state == FundedChargeState.PENDING.value,
    )
    for held in db.scalars(
        select(MoneyWaiting).where(MoneyWaiting.tenant_id == tenant_id, ~still)
    ).all():
        db.delete(held)
    db.flush()


def show_short(
    db: Session,
    tenant_id: UUID,
    account_id: UUID,
    charge_ref: str,
    description: str,
    left: Money,
    since: datetime,
) -> None:
    """A paid charge the money no longer covers: the customer's list says what is
    left. It goes when the charge is covered again, or with its invoice."""
    held = db.scalar(
        select(MoneyWaiting).where(
            MoneyWaiting.tenant_id == tenant_id,
            MoneyWaiting.charge_ref == charge_ref,
        )
    )
    if held is None:
        held = MoneyWaiting(tenant_id=tenant_id, charge_ref=charge_ref, since=since)
        db.add(held)
    held.billing_account_id = account_id
    held.customer_id = _customer_of(db, TenantScope(tenant_id), account_id)
    held.description = f"{description[:200]}: paid, more is needed"
    held.amount = left.amount
    held.currency = left.currency.code
    db.flush()


def refresh_short(
    db: Session, tenant_id: UUID, account_id: UUID
) -> list[tuple[Any, Money | None]]:
    """Writes and tells what is short on each paid charge of one account, or
    removes its row. Hands back what each is short, for `say_short`."""
    scope = TenantScope(tenant_id)
    ports = charge_ports()
    policy = flows._read_policy(db, scope, ports)
    ctx = flows._Ctx(db, scope, tenant_id, ports, policy)
    said: list[tuple[Any, Money | None]] = []
    for row, found in flows.paid_shorts(ctx, account_id):
        key = flows.key_for_charge_ref(row.charge_ref)
        if found is None or found[0] <= 0:
            not_waiting(db, tenant_id, row.charge_ref)
            if found is not None:
                said.append((key, None))
            continue
        left = Money.of(found[0], found[1].currency)
        said.append((key, left))
        charge = charge_of(db, tenant_id, key)
        what = "A charge" if charge is None else charge.description
        show_short(
            db, tenant_id, account_id, row.charge_ref, what, left, row.created_at
        )
        tell_short(
            db,
            tenant_id,
            account_id,
            left=left,
            what=what,
            key=f"{row.id}:{left.amount}",
        )
    db.flush()
    return said


def say_short(
    db: Session,
    tenant_id: UUID,
    account_id: UUID,
    found: list[tuple[Any, Money | None]],
) -> None:
    """The same figures in "Charges waiting". A save of its own, as `say_why`."""
    if found:
        account_first(db, tenant_id, account_id)
    for key, left in found:
        waiting.paid_short(db, tenant_id, key, left)


def refresh_account(
    db: Session,
    tenant_id: UUID,
    account_id: UUID,
    now: datetime,
    refused: list[tuple[Any, DocumentsRefused]] | None = None,
    priced: list[Any] | None = None,
) -> int:
    """Say each waiting charge of one account as it stands; answers how many.
    ``refused`` and ``priced`` are handed back for `say_why`."""
    scope = TenantScope(tenant_id)
    ports = charge_ports()
    policy = flows._read_policy(db, scope, ports)
    ctx = flows._Ctx(db, scope, tenant_id, ports, policy)
    waiting = db.scalars(
        select(FundedChargeInstance)
        .where(
            FundedChargeInstance.tenant_id == tenant_id,
            FundedChargeInstance.billing_account_id == account_id,
            FundedChargeInstance.state == FundedChargeState.PENDING.value,
            # paid for: nothing is still to pay
            FundedChargeInstance.paid_from.is_(None),
        )
        # in the order money pays them: the first gets the goodwill
        .order_by(
            *flows._ranks(db, scope),
            FundedChargeInstance.created_at,
            FundedChargeInstance.id,
        )
    ).all()
    customer = _customer_of(db, scope, account_id)
    gifts: dict[str, Decimal] = {}  # goodwill naming no invoice, taken off once
    said = 0
    for row in waiting:
        key = flows.key_for_charge_ref(row.charge_ref)
        charge = charge_of(db, tenant_id, key)
        try:
            rated = ports.charges.read(db, scope=scope, key=key)
            amount = (
                None
                if rated is None or charge is None
                # what money arriving now would pay
                else flows._amount_at(ctx, rated, max(rated.due_at, now))
            )
        except DocumentsRefused as error:
            amount = None  # this one only: nothing is asked until it can be
            if refused is not None:
                refused.append((key, error))
        else:
            if priced is not None and amount is not None:
                priced.append(rated)
        held = db.scalar(
            select(MoneyWaiting).where(
                MoneyWaiting.tenant_id == tenant_id,
                MoneyWaiting.charge_ref == row.charge_ref,
            )
        )
        if charge is None or amount is None:
            if held is not None:
                db.delete(held)  # no longer asked
            continue
        if held is None:
            held = MoneyWaiting(
                tenant_id=tenant_id,
                charge_ref=row.charge_ref,
                since=row.created_at,
            )
            db.add(held)
        held.billing_account_id = account_id
        held.customer_id = customer
        held.description = charge.description[:255]
        held.from_day = (
            None
            if charge.starts_at is None
            else company_day(db, tenant_id, charge.starts_at)
        )
        held.to_day = (
            None
            if charge.ends_at is None
            # a period ends where the next begins: its last day is the one before
            else company_day(db, tenant_id, charge.ends_at - timedelta(seconds=1))
        )
        ahead = paid_ahead(db, scope, account_id, key)
        # what was paid ahead for it is not asked again
        left = max(
            amount.amount - (Decimal(0) if ahead is None else ahead[1]), Decimal(0)
        )
        # nor is what the account's goodwill pays (D-1264)
        code = amount.currency.code
        if code not in gifts:
            gifts[code] = flows.goodwill_for_waiting(ctx, account_id, code)
        given = min(gifts[code], left)
        gifts[code] -= given
        held.amount = left - given
        held.currency = code
        said += 1
    db.flush()
    return said


def say_why(
    db: Session,
    tenant_id: UUID,
    account_id: UUID,
    now: datetime,
    refused: list[tuple[Any, DocumentsRefused]],
    priced: list[Any],
) -> None:
    """Why a charge is not asked, kept in "Charges waiting"; and, once it can be
    priced again, what is left to pay. A save of its own, after the refresh:
    that list is locked before this one."""
    if refused or priced:
        account_first(db, tenant_id, account_id)
    for key, error in refused:
        if error.code in waiting.NEVER:
            continue
        # said already: the time it was last tried stays
        if waiting.reason_of(db, tenant_id, key) != str(error.said)[:400]:
            waiting.keep(db, tenant_id, key, account_id, error)
    if not priced:
        return
    scope = TenantScope(tenant_id)
    ports = charge_ports()
    policy = flows._read_policy(db, scope, ports)
    ctx = flows._Ctx(db, scope, tenant_id, ports, policy)
    for rated in priced:
        flows._say_short(ctx, rated, account_id, max(rated.due_at, now))


__all__ = [
    "TABLE",
    "MoneyWaiting",
    "drop_settled",
    "not_waiting",
    "refresh_account",
    "refresh_short",
    "say_short",
    "say_why",
    "show_short",
]


# what a merge and a retiring do with each column that may name a person
says(
    MoneyWaiting.customer_id, ignored("a customer account, which a merge never changes")
)


# Ids that are no key in the database, and what each one is.
for _model, _column, _said in (
    (
        MoneyWaiting,
        "customer_id",
        reference(
            "Customer",
            why=(
                "The customer of the account, empty where it has none; it decides "
                "which waiting charges a customer sees as their own. No database "
                "key."
            ),
        ),
    ),
):
    _model.__table__.c[_column].info.update(_said.column.info)
