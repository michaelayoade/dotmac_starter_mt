"""One count per address for every road that asks its holder to confirm a yes,
so that two of them don't both write to one address."""

from __future__ import annotations

from datetime import datetime, timedelta
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.settings_resolver import resolve
from sqlalchemy.orm import Session

from dotmac_party.directory import normalised
from dotmac_party.models import AddressAsk
from dotmac_party.settings import ADDRESS_ASK_DAYS


def address_asked(
    db: Session, tenant_id: UUID, channel: str, value: str, *, now: datetime
) -> bool:
    """True, and recorded, when this address may be asked now; False when it
    was asked within the days set. Call it inside the savepoint that sends the
    message, so that a message not sent leaves nothing recorded. Rows older
    than the days are removed: nothing is kept that no longer holds anybody
    back."""
    wanted = normalised(channel, value)
    since = now - timedelta(
        days=int(resolve(db, ADDRESS_ASK_DAYS, tenant_id=tenant_id))
    )
    # two roads at once: the second waits and sees what the first recorded
    db.execute(
        sa.select(
            sa.func.pg_advisory_xact_lock(
                sa.func.hashtext(f"party.address_ask:{tenant_id}:{channel}:{wanted}")
            )
        )
    )
    db.execute(
        sa.delete(AddressAsk).where(
            AddressAsk.tenant_id == tenant_id, AddressAsk.asked_at <= since
        )
    )
    if db.scalar(
        sa.select(AddressAsk.address).where(
            AddressAsk.tenant_id == tenant_id,
            AddressAsk.channel == channel,
            AddressAsk.address == wanted,
        )
    ):
        return False
    db.add(
        AddressAsk(tenant_id=tenant_id, channel=channel, address=wanted, asked_at=now)
    )
    db.flush()
    return True


__all__ = ["address_asked"]
