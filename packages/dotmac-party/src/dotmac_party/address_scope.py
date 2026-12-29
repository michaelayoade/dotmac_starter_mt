"""Whose address a person may see in a list of bare addresses, such as the
blocked ones (D-1796). Who holds `party.see_all` sees every one; anybody else
only those of customers and their contacts. Party hands this to whoever keeps
such a list and may not import it."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.dataset_query import for_company
from dotmac_kernel.models import Party
from sqlalchemy.orm import Session, aliased

from dotmac_party import openers
from dotmac_party.directory import CLAIMED
from dotmac_party.models import PartyContactPoint


class AddressScope:
    def rights(self) -> tuple[str, ...]:
        """The rights `within` asks about, for a page to look up."""
        return (openers.SEE_ALL,)

    def within(
        self,
        db: Session,
        tenant_id: UUID,
        can: Callable[[str], bool],
        party_column: Any,
        address_column: Any,
    ) -> Any:
        """The condition on a row of addresses; ``None``: every row."""
        if can(openers.SEE_ALL):
            return None
        found = [
            for_company(openers.running(opener, tenant_id), db, tenant_id).subquery()
            for opener in openers.loaded_openers().values()
            if opener.customer
        ]
        if not found:
            return sa.false()
        # the second column of `running` is the party
        customers = sa.union_all(*(sa.select(list(f.c)[1]) for f in found))
        # a name of its own: the asker's question may join Party itself
        owner = aliased(Party)
        return sa.or_(
            party_column.in_(customers),
            sa.exists(
                sa.select(owner.id).where(
                    owner.tenant_id == tenant_id,
                    owner.id.in_(customers),
                    sa.func.lower(owner.email) == address_column,
                )
            ),
            sa.exists(
                sa.select(PartyContactPoint.id).where(
                    PartyContactPoint.tenant_id == tenant_id,
                    PartyContactPoint.party_id.in_(customers),
                    PartyContactPoint.is_active.is_(True),
                    PartyContactPoint.verification_status != CLAIMED,
                    # a number is blocked as its digits, and may be kept with "+"
                    sa.or_(
                        PartyContactPoint.normalized_value == address_column,
                        PartyContactPoint.normalized_value
                        == sa.literal("+") + address_column,
                    ),
                )
            ),
        )


__all__ = ["AddressScope"]
