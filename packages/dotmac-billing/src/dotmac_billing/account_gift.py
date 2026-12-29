"""An account given to a customer: what it was before, what the customer sees
of it, and the way back.

One row per gift. The database fills when it was given and what stood on the
account then, and lets the customer go only while nothing was added since."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.command_guard import hold_under_root
from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    existing,
    kept,
    kind,
    none,
    reference,
)
from dotmac_kernel.models import Base, Tenant, uuid_pk
from dotmac_kernel.namespaces import schema_table_args
from dotmac_kernel.party_held import ignored, says
from dotmac_kernel.settings_models import SettingDomain, SettingValueType
from dotmac_kernel.settings_resolver import SettingSpec, register_specs
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, Session, mapped_column

from dotmac_billing import models
from dotmac_billing.account_closing import ACCOUNT_HOLDS_POINT, _account
from dotmac_billing.errors import BillingRuleViolation
from dotmac_billing.models import SCHEMA

#: What ``account_footprint`` counts, each as the refusal says it.
_SINCE: Final = {
    "documents": "an invoice or credit note was made or issued",
    "document_events": "an invoice or credit note was changed",
    "drafts": "an invoice was drafted",
    "payments": "money was received",
    "bookings": "money was booked, moved, given back or asked back",
    "charges": "a charge was asked",
    "withheld_tax": "withheld tax was recorded or released",
    "held_money": "money was held or set aside",
    "credits": "a credit or write-off was given or changed",
    "terms": "the account's terms were set",
    "paid_days": "paid days were changed",
    "bounced": "money bounced",
}
_NO_GIFT: Final = "it was not given to a customer here: there is no way back"
#: What the box on "Give a customer" opens with.
SEES_EARLIER: SettingSpec[bool] = SettingSpec(
    domain=SettingDomain("billing"),
    key="given_account_shows_earlier",
    value_type=SettingValueType("boolean"),
    default=False,
    label="A customer given an account also sees what was on it before",
)
register_specs([SEES_EARLIER])


class AccountGift(Base):
    __tablename__ = "account_gifts"
    __table_args__ = (schema_table_args(SCHEMA),)

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        sa.Uuid(),
        sa.ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"),
        nullable=False,
    )
    billing_account_id: Mapped[UUID] = mapped_column(sa.Uuid(), nullable=False)
    customer_id: Mapped[UUID] = mapped_column(sa.Uuid(), nullable=False)
    #: The account's own name and address before; private as on the account.
    holder_name: Mapped[str | None] = mapped_column(sa.String(255))
    holder_address: Mapped[str | None] = mapped_column(sa.String(500))
    #: Whether the customer sees what was on the account before the gift.
    sees_earlier: Mapped[bool] = mapped_column(
        sa.Boolean(), nullable=False, server_default=sa.false()
    )
    #: Both written by the database, whatever the app sends.
    given_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=func.clock_timestamp(),
    )
    footprint: Mapped[dict[str, int]] = mapped_column(
        JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")
    )
    given_by: Mapped[UUID | None] = mapped_column(sa.Uuid())
    narrowed_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    narrowed_by: Mapped[UUID | None] = mapped_column(sa.Uuid())
    taken_back_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    taken_back_by: Mapped[UUID | None] = mapped_column(sa.Uuid())


#: Written by billing's account commands only; a row is ended by its date, never
#: removed.
existing(
    AccountGift,
    kind(
        "account_gift",
        "Account given to a customer",
        read="billing.account.read",
        change="billing.account.give_customer",
        lifecycle=none("open until it is taken back, by its date"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="customer_id",
        ends=kept("Who was given an account, and what it saw: evidence."),
        written_by="command",
        made_by=("billing.account.give_customer",),
    ),
    private=("holder_name", "holder_address"),
)


def open_gift(db: Session, tenant_id: UUID, account_id: UUID) -> AccountGift | None:
    return db.scalar(
        select(AccountGift).where(
            AccountGift.tenant_id == tenant_id,
            AccountGift.billing_account_id == account_id,
            AccountGift.taken_back_at.is_(None),
        )
    )


def hidden_from(created_at: Any, tenant_id: UUID, account_id: UUID) -> Any:
    """A condition: true where a record saved at ``created_at`` is from before
    the account was given and its customer is not to see it."""
    gift = AccountGift
    return (
        select(gift.id)
        .where(
            gift.tenant_id == tenant_id,
            gift.billing_account_id == account_id,
            gift.taken_back_at.is_(None),
            gift.sees_earlier.is_(False),
            gift.given_at > created_at,
        )
        .exists()
    )


def before_the_gift(
    db: Session, tenant_id: UUID, account_id: UUID, created_at: datetime
) -> bool:
    """Whether the account's customer is not to see a record saved then."""
    gift = open_gift(db, tenant_id, account_id)
    return gift is not None and not gift.sees_earlier and created_at < gift.given_at


def invoices_kept_from_customer(
    db: Session, tenant_id: UUID, account_id: UUID
) -> frozenset[UUID]:
    """The invoices from before a gift that hides them: their customer is not
    reminded of what they can't see."""
    gift = open_gift(db, tenant_id, account_id)
    if gift is None or gift.sees_earlier:
        return frozenset()
    document = models.BillingDocument
    return frozenset(
        db.scalars(
            select(document.id).where(
                document.tenant_id == tenant_id,
                document.billing_account_id == account_id,
                document.document_kind == "invoice",
                document.created_at < gift.given_at,
            )
        )
    )


def hidden_debt_by_version(
    db: Session, tenant_id: UUID, account_id: UUID, through: int
) -> dict[int, Decimal]:
    """What the invoices kept from the account's customer asked at each version
    of the account's ledger up to ``through``, by the database's own measure of
    an invoice at a version (payments, credits, write-offs, voids). A version
    not named: nothing."""
    hidden = invoices_kept_from_customer(db, tenant_id, account_id)
    if not hidden:
        return {}
    group = models.PostingGroup
    of_account = (
        group.tenant_id == tenant_id,
        group.billing_account_id == account_id,
    )
    # the version each invoice began to ask something; one never issued never did
    born: dict[UUID, int] = {}
    issues = {f"document:{each}:issue": each for each in hidden}
    for ref, version in db.execute(
        select(group.source_ref, group.source_version).where(
            *of_account, group.source_ref.in_(issues)
        )
    ):
        born[issues[ref]] = version
    basis = models.OpeningReceivableBasis
    for invoice, version in db.execute(
        select(basis.document_id, basis.source_version).where(
            basis.tenant_id == tenant_id, basis.document_id.in_(hidden)
        )
    ):
        born[invoice] = version
    late = models.OpeningLateItem
    for invoice, version in db.execute(
        select(late.document_id, group.source_version)
        .join(group, group.id == late.posting_group_id)
        .where(
            *of_account,
            late.tenant_id == tenant_id,
            late.kind == "debit",
            late.document_id.in_(hidden),
        )
    ):
        born[invoice] = version
    held: dict[int, Decimal] = {}
    for invoice, first in born.items():
        room = func.mod_billing.opening_invoice_room_at(
            invoice, account_id, group.source_version, tenant_id
        )
        for version, amount in db.execute(
            select(group.source_version, room).where(
                *of_account, group.source_version.between(first, through)
            )
        ):
            held[version] = held.get(version, Decimal(0)) + Decimal(amount)
    return held


def invoices_of_account(
    db: Session, tenant_id: UUID, account_id: UUID
) -> tuple[UUID, ...]:
    """The account's invoices, for whoever holds something against one."""
    document = models.BillingDocument
    return tuple(
        db.scalars(
            select(document.id).where(
                document.tenant_id == tenant_id,
                document.billing_account_id == account_id,
                document.document_kind == "invoice",
            )
        )
    )


def obstacles(db: Session, tenant_id: UUID, account_id: UUID) -> tuple[str, ...]:
    """Everything that keeps the account with its customer. Reads only."""
    gift = open_gift(db, tenant_id, account_id)
    if gift is None:
        return (_NO_GIFT,)
    now = db.scalar(select(func.mod_billing.account_footprint(tenant_id, account_id)))
    said = [
        f"{words} since it was given"
        for key, words in _SINCE.items()
        if (now or {}).get(key, 0) != gift.footprint.get(key, 0)
    ]
    try:
        entries = active_contributions(ACCOUNT_HOLDS_POINT)
    except ContributionError:  # nothing is composed
        entries = ()
    # ``holds``: what runs on the account; ``tied``, optional: what somebody
    # began that would still land on it
    for entry in entries:
        partner: Any = entry.target  # type: ignore[attr-defined]
        said += partner.holds(db, tenant_id, account_id)
        if tied := getattr(partner, "tied", None):
            said += tied(db, tenant_id, account_id)
    return tuple(said)


def narrow(db: Session, scope: Any, value: Any) -> Any:
    """From now on the customer sees the account only from the gift on."""
    account = _account(db, scope, value.billing_account_id)
    gift = open_gift(db, scope.tenant_id, account.id)
    if gift is None or not gift.sees_earlier:
        raise BillingRuleViolation("account_gift", "nothing earlier is shown")
    hold_under_root(db, [gift])
    gift.sees_earlier = False
    gift.narrowed_at, gift.narrowed_by = datetime.now(UTC), value.by
    db.flush()
    return account


def take_back(db: Session, scope: Any, value: Any) -> Any:
    account = _account(db, scope, value.billing_account_id)
    if found := obstacles(db, scope.tenant_id, account.id):
        raise BillingRuleViolation("account_given", "; ".join(found))
    gift = open_gift(db, scope.tenant_id, account.id)
    assert gift is not None
    hold_under_root(db, [gift])
    account.customer_id = None
    account.holder_name = gift.holder_name
    account.holder_address = gift.holder_address
    db.flush()  # the gift is still open: the database asks it
    gift.taken_back_at, gift.taken_back_by = datetime.now(UTC), value.by
    db.flush()
    return account


__all__ = [
    "AccountGift",
    "hidden_from",
    "invoices_of_account",
    "narrow",
    "obstacles",
    "open_gift",
    "take_back",
]


says(
    AccountGift.customer_id, ignored("a customer account, which a merge never changes")
)


# Ids that are no key in the database, and what each one is.
for _model, _column, _said in (
    (
        AccountGift,
        "billing_account_id",
        reference(
            "Billing account", why="A billing account of this module; no database key."
        ),
    ),
    (
        AccountGift,
        "customer_id",
        reference(
            "Customer",
            why=(
                "The customer the account was given to; what they see from before "
                "the gift is said on this row. No database key."
            ),
        ),
    ),
    (
        AccountGift,
        "given_by",
        reference("Given by", why="Who gave the account to the customer."),
    ),
    (
        AccountGift,
        "narrowed_by",
        reference(
            "Narrowed by", why="Who later hid the earlier invoices from that customer."
        ),
    ),
    (
        AccountGift,
        "taken_back_by",
        reference("Taken back by", why="Who took the account back."),
    ),
):
    _model.__table__.c[_column].info.update(_said.column.info)
