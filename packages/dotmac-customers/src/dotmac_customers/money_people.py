"""Who of a customer is told about invoices and payments: told to collections."""

from __future__ import annotations

from typing import Final
from uuid import UUID

from dotmac_kernel.contributions import Contribution, Partner
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_customers.models import ContactMark, CustomerAccount, CustomerContact
from dotmac_customers.points import MARKS_POINT, MarkKind

_MARK: Final = "money"


class _People:
    def parties(self, db: Session, tenant_id: UUID, customer_id: UUID) -> list[UUID]:
        """The customer and the contacts with a confirmed mark for money."""
        customer = db.get(CustomerAccount, customer_id)
        if customer is None or customer.tenant_id != tenant_id:
            return []
        marked = db.scalars(
            select(CustomerContact.party_id)
            .join(ContactMark, ContactMark.contact_id == CustomerContact.id)
            .where(
                CustomerContact.tenant_id == tenant_id,
                CustomerContact.account_id == customer.id,
                CustomerContact.active.is_(True),
                ContactMark.mark == _MARK,
                ContactMark.confirmed_at.is_not(None),
            )
        ).all()
        own = [] if customer.party_id is None else [customer.party_id]
        return list(dict.fromkeys([*own, *marked]))


MONEY_PEOPLE: Final = (
    Contribution(
        MARKS_POINT, MarkKind(_MARK, "Invoices and payments", staff_only=True)
    ),
    Contribution("collections.people", Partner("customers", _People())),
)


def marked_contacts(
    db: Session, tenant_id: UUID, parties: list[UUID], mark: str
) -> list[UUID]:
    """The contacts of these customers who confirmed this kind of message."""
    return list(
        db.scalars(
            select(CustomerContact.party_id)
            .join(ContactMark, ContactMark.contact_id == CustomerContact.id)
            .join(CustomerAccount, CustomerAccount.id == CustomerContact.account_id)
            .where(
                CustomerContact.tenant_id == tenant_id,
                CustomerAccount.tenant_id == tenant_id,
                CustomerAccount.party_id.in_(parties),
                CustomerContact.active.is_(True),
                ContactMark.mark == mark,
                ContactMark.confirmed_at.is_not(None),
            )
        )
    )


def account_contacts(
    db: Session, tenant_id: UUID, account_id: UUID, mark: str
) -> list[UUID]:
    """The contacts of this one account who confirmed this kind of message."""
    return list(
        db.scalars(
            select(CustomerContact.party_id)
            .join(ContactMark, ContactMark.contact_id == CustomerContact.id)
            .where(
                CustomerContact.tenant_id == tenant_id,
                CustomerContact.account_id == account_id,
                CustomerContact.active.is_(True),
                ContactMark.mark == mark,
                ContactMark.confirmed_at.is_not(None),
            )
        )
    )


def money_parties(db: Session, tenant_id: UUID, customer_id: UUID) -> list[UUID]:
    """Who is told about this customer's invoices and payments."""
    return _People().parties(db, tenant_id, customer_id)
