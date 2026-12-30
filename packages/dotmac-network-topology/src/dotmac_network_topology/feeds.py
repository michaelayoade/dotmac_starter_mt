"""Which end of a link feeds the other: said by a person, or proposed from what
the devices report and confirmed by a person. A proposal changes nothing until
then."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any, Final, Protocol
from uuid import UUID

from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.jobs import JobOutcome
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from dotmac_network_topology import service
from dotmac_network_topology.contracts import (
    LinkKind,
    LinkState,
    RecordObservedLink,
)
from dotmac_network_topology.models import Link

#: Its entries' targets are :class:`Reports`.
FEEDS: Final = "network_topology.feeds"


class Reports(Protocol):
    def proposals(
        self, sessions: Any, tenant_id: UUID
    ) -> Iterable[tuple[str, str, str]]:
        """``(feeder, fed, link kind)`` as the devices report it."""
        ...


def propose(
    db: Session,
    *,
    tenant_id: UUID,
    feeder: str,
    fed: str,
    kind: str,
    now: datetime,
) -> bool:
    """Put the proposal on the link between the two, recording the link as seen
    when there is none. Nothing where a direction is already said."""
    links = db.scalars(
        select(Link)
        .where(
            Link.tenant_id == tenant_id,
            or_(
                (Link.left_ref == feeder) & (Link.right_ref == fed),
                (Link.left_ref == fed) & (Link.right_ref == feeder),
            ),
        )
        .order_by(Link.created_at, Link.id)
    ).all()
    standing = [row for row in links if row.state != LinkState.WITHDRAWN.value]
    if any(row.direction == "directed" for row in standing):
        return False
    if not standing:
        if links:  # a person withdrew it: not brought back
            return False
        made = service.record_observed_link(
            db,
            tenant_id=tenant_id,
            command=RecordObservedLink(
                left_ref=feeder,
                right_ref=fed,
                kind=LinkKind(kind),
                source_ref="devices",
                observed_at=now,
                fingerprint=f"feeds:{feeder}:{fed}"[:128],
            ),
        )
        standing = [db.get(Link, made.id)]
    row = standing[0]
    if row.suggested_feeder == feeder:
        return False
    row.suggested_feeder = feeder
    db.flush()
    return True


def propose_feeds(sessions: Any, scope: object, context: Any) -> JobOutcome:
    tenant_id = context.tenant_id
    if tenant_id is None:
        raise ValueError("an organisation's job without its organisation")
    try:
        entries = active_contributions(FEEDS)
    except ContributionError:
        entries = ()
    now = datetime.now(UTC)
    proposed = 0
    for entry in entries:
        found = list(entry.target.proposals(sessions, tenant_id))  # type: ignore[attr-defined]
        with sessions.transaction() as db:
            for feeder, fed, kind in found:
                if feeder != fed:
                    proposed += propose(
                        db,
                        tenant_id=tenant_id,
                        feeder=feeder,
                        fed=fed,
                        kind=kind,
                        now=now,
                    )
    return JobOutcome(detail=f"proposed {proposed}", counters={"proposed": proposed})


__all__ = ["FEEDS", "Reports", "propose", "propose_feeds"]
