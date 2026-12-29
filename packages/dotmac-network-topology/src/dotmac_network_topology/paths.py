"""What a device is reached through, as far as the links say.

A one-way link says its From feeds its To. A two-way link says nothing about
which side the other is reached from, so then the links don't say.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import or_, select

from dotmac_network_topology.contracts import LinkKind, LinkState
from dotmac_network_topology.models import Link

#: Links something travels over; a logical link or a tunnel rides on these.
_CARRYING = (
    LinkKind.PHYSICAL.value,
    LinkKind.WIRELESS.value,
    LinkKind.FORWARDING.value,
)


class Paths:
    def above(self, db: Any, tenant_id: UUID, device_ref: str) -> list[str] | None:
        """The devices ``device_ref`` is fed by, or ``None`` when unsaid."""
        links = db.scalars(
            select(Link).where(
                Link.tenant_id == tenant_id,
                Link.state != LinkState.WITHDRAWN.value,
                Link.kind.in_(_CARRYING),
                or_(Link.left_ref == device_ref, Link.right_ref == device_ref),
            )
        ).all()
        if any(link.direction != "directed" for link in links):
            return None
        fed = {link.left_ref for link in links if link.right_ref == device_ref}
        return sorted(fed) or None


__all__ = ["Paths"]
