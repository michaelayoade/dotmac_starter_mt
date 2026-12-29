"""The hook for an app with Customers: who a sender is, and their names.

Only this file knows customers and party; the app calls `install` where both
are composed. Without it an inbox runs with no customers at all.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from uuid import UUID

import sqlalchemy as sa
from dotmac_customers import accounts_seen, party_of
from dotmac_customers.signins import someone_signs_in
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_party import (
    PartyChangeRefused,
    Through,
    add_contact_value,
    address_holders,
    normalised,
)
from sqlalchemy.orm import Session

from dotmac_inbox.screens.ports import install_customer_port

_REFUSED = T("inbox.refused.address", "The address could not be added.")


class _Customers:
    def exists(self, db: Session, tenant_id: UUID, customer_id: UUID) -> bool:
        seen = accounts_seen(tenant_id).subquery()
        found = db.scalar(sa.select(seen.c.id).where(seen.c.id == customer_id))
        return found is not None

    def names(
        self, db: Session, tenant_id: UUID, ids: Sequence[UUID]
    ) -> Mapping[UUID, str]:
        seen = accounts_seen(tenant_id).subquery()
        rows = db.execute(sa.select(seen.c.id, seen.c.name).where(seen.c.id.in_(ids)))
        return {row[0]: row[1] for row in rows}

    def of_contact(
        self,
        db: Session,
        tenant_id: UUID,
        form: str,
        contact: str,
        *,
        proved_only: bool = False,
    ) -> UUID | None:
        try:
            value = normalised(form, contact)
        except ValueError:
            return None
        holders = address_holders(tenant_id, value, proved_only=proved_only)
        seen = accounts_seen(tenant_id).subquery()
        found = db.scalars(
            sa.select(seen.c.id).where(seen.c.party_id.in_(holders)).limit(2)
        ).all()
        return found[0] if len(found) == 1 else None

    def has_contact(
        self,
        db: Session,
        tenant_id: UUID,
        customer_id: UUID,
        form: str,
        contact: str,
    ) -> bool:
        try:
            value = normalised(form, contact)
        except ValueError:
            return False
        theirs = party_of(db, tenant_id, customer_id)
        if theirs is None:
            return False
        # a claimed address opens nothing of theirs
        found = db.scalar(
            address_holders(tenant_id, value, proved_only=True, party_id=theirs).limit(
                1
            )
        )
        return found is not None

    def party_of(self, db: Session, tenant_id: UUID, customer_id: UUID) -> UUID | None:
        return party_of(db, tenant_id, customer_id)

    def accounts_of_party(
        self, db: Session, tenant_id: UUID, party_id: UUID
    ) -> Sequence[UUID]:
        seen = accounts_seen(tenant_id).subquery()
        return db.scalars(sa.select(seen.c.id).where(seen.c.party_id == party_id)).all()

    def signs_in(
        self,
        db: Session,
        tenant_id: UUID,
        customer_id: UUID,
        *,
        email: str | None = None,
    ) -> bool:
        return someone_signs_in(db, tenant_id, customer_id, email=email)

    def add_address(
        self, ctx: ListContext, customer_id: UUID, form: str, contact: str
    ) -> None:
        theirs = party_of(ctx.db, ctx.tenant_id, customer_id)
        if theirs is None:
            raise ActionRefused(_REFUSED)
        try:
            add_contact_value(
                ctx.db,
                scope=TenantScope(ctx.tenant_id),
                can=ctx.can,
                actor=ctx.actor.id,
                through=Through("customer", customer_id),
                party_id=theirs,
                channel=form,
                value=contact,
                claimed=True,
            )
        except (PartyChangeRefused, ValueError) as exc:
            raise ActionRefused(_REFUSED) from exc


def install() -> None:
    install_customer_port(_Customers())


#: Composed only where inbox and customers are both there; `install` wires it.
module = ModuleManifest(
    code="inbox_customers",
    version="0.1.0",
    joins=("inbox", "customers", "party"),
    effects=("none",),
)
