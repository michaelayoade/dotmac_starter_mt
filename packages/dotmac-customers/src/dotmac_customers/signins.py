"""Whether anybody can sign in and see a customer account: asked before a link
to sign in at is sent to them."""

from __future__ import annotations

from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.datasets import accounts_of
from dotmac_kernel.models import PortalAccess
from dotmac_kernel.web_surfaces import CUSTOMER
from sqlalchemy.orm import Session

from dotmac_customers.models import CustomerAccount, PortalRole
from dotmac_customers.queries import people_reached


def someone_signs_in(
    db: Session,
    tenant_id: UUID,
    account_id: UUID,
    need: str = "requests",
    *,
    person_id: UUID | None = None,
    email: str | None = None,
) -> bool:
    """A live sign-in that reaches this account for ``need``, as the app's own
    portal reads it. No portal composed: nobody. ``person_id``/``email``: only
    the sign-in of that person or address counts."""
    account = db.get(CustomerAccount, account_id)
    if account is None or account.tenant_id != tenant_id:
        return False
    reached = people_reached(tenant_id).subquery()
    named = sa.select(reached.c.person_id).where(reached.c.account_id == account_id)
    given = sa.select(PortalRole.person_party_id).where(
        PortalRole.tenant_id == tenant_id,
        PortalRole.account_id == account_id,
        PortalRole.status == "active",
    )
    people = db.scalars(
        sa.select(PortalAccess.party_id).where(
            PortalAccess.tenant_id == tenant_id,
            PortalAccess.audience == CUSTOMER,
            PortalAccess.is_active.is_(True),
            *([] if person_id is None else [PortalAccess.party_id == person_id]),
            *(
                []
                if email is None
                else [sa.func.lower(PortalAccess.email) == email.strip().lower()]
            ),
            sa.or_(
                PortalAccess.party_id.in_(named),
                PortalAccess.party_id.in_(given),
            ),
        )
    ).all()
    for person in people:
        theirs = accounts_of(CUSTOMER, person, need)
        if theirs is None:
            return False
        if db.scalar(
            sa.select(CustomerAccount.id).where(
                CustomerAccount.tenant_id == tenant_id,
                CustomerAccount.id == account_id,
                CustomerAccount.id.in_(theirs),
            )
        ):
            return True
    return False
