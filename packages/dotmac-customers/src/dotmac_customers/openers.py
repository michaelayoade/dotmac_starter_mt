"""The two records of this module that open a person or company."""

from uuid import UUID

from dotmac_kernel.models import Party
from dotmac_party import Opener
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_customers.models import SCHEMA, CustomerAccount

CUSTOMER_OPENER = Opener(
    code="customer",
    schema=SCHEMA,
    table="customer_accounts",
    party_column="party_id",
    state_column="status",
    ended=("closed",),
    read_right="customers.read",
    change_right="customers.manage",
    identity_right="customers.identity",
    customer=True,
)
#: A contact opens no identity details.
CONTACT_OPENER = Opener(
    code="customer_contact",
    schema=SCHEMA,
    table="customer_contacts",
    party_column="party_id",
    state_column="active",
    ended=("false",),
    read_right="customers.read",
    change_right="customers.manage",
    customer=True,
)


def follow_name(db: Session, tenant_id: UUID, party_id: UUID) -> None:
    """A customer's name is its person's or company's: every account of theirs
    shows it, closed ones too. What was already issued keeps the name on it."""
    party = db.get(Party, party_id)
    if party is None or party.tenant_id != tenant_id:
        return
    name = party.display_name[:200]
    for account in db.scalars(
        select(CustomerAccount)
        .where(
            CustomerAccount.tenant_id == tenant_id,
            CustomerAccount.party_id == party_id,
        )
        .with_for_update()
    ):
        if account.display_name != name:
            account.display_name = name
    db.flush()
