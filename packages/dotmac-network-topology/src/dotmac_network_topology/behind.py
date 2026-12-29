"""The devices a device feeds, for whoever asks what an outage reaches. Only a
direction a person has said counts."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from dotmac_network_topology.contracts import LinkState
from dotmac_network_topology.models import Link


def behind(db: Session, tenant_id: UUID, ref: str) -> list[str]:
    return list(
        db.scalars(
            select(Link.right_ref).where(
                Link.tenant_id == tenant_id,
                Link.left_ref == ref,
                Link.direction == "directed",
                Link.state != LinkState.WITHDRAWN.value,
            )
        )
    )


class Links:
    """What feeds what, where it is sure, and what is only linked."""

    def fed_only_by(self, db: Session, tenant_id: UUID, ref: str) -> str:
        """The one device whose link feeds ``ref``, or "": two feeds, or a link
        to it that does not say which way, is not sure."""
        feeders = set(
            db.scalars(
                select(Link.left_ref).where(
                    Link.tenant_id == tenant_id,
                    Link.right_ref == ref,
                    Link.direction == "directed",
                    Link.state != LinkState.WITHDRAWN.value,
                )
            )
        )
        if len(feeders) != 1:
            return ""
        unsaid = set(self.next_to(db, tenant_id, ref)) - feeders
        return "" if unsaid else feeders.pop()

    def next_to(self, db: Session, tenant_id: UUID, ref: str) -> list[str]:
        """Linked to ``ref`` by a link that does not say which feeds which."""
        rows = db.execute(
            select(Link.left_ref, Link.right_ref).where(
                Link.tenant_id == tenant_id,
                or_(Link.left_ref == ref, Link.right_ref == ref),
                Link.direction != "directed",
                Link.state != LinkState.WITHDRAWN.value,
            )
        )
        return [right if left == ref else left for left, right in rows]
