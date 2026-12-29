"""Which link still uses a port, for who would retire it."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import or_, select

from dotmac_network_topology.contracts import LinkState
from dotmac_network_topology.models import Link


def port_use(db: Any, tenant_id: UUID, port_id: UUID) -> str:
    """ "" when no standing link uses the port, else the first that does."""
    link = db.scalar(
        select(Link)
        .where(
            Link.tenant_id == tenant_id,
            Link.state != LinkState.WITHDRAWN.value,
            or_(Link.left_port_id == port_id, Link.right_port_id == port_id),
        )
        .order_by(Link.created_at, Link.id)
        .limit(1)
    )
    return "" if link is None else f"{link.left_ref} to {link.right_ref}"
