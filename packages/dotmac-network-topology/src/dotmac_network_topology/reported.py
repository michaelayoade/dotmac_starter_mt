"""What the devices themselves report as links, kept beside the recorded links
with the difference. Nothing recorded changes: a person records or withdraws."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any, Final, Protocol
from uuid import UUID, uuid4

from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.jobs import JobOutcome
from sqlalchemy import delete, or_, select
from sqlalchemy.orm import Session

from dotmac_network_topology.contracts import LinkState
from dotmac_network_topology.models import Link, ReportedLink

#: Its entries' targets are :class:`Neighbours`.
NEIGHBOURS: Final = "network_topology.neighbours"


class Neighbours(Protocol):
    def neighbours(
        self, sessions: Any, tenant_id: UUID
    ) -> Iterable[tuple[str, Sequence[tuple[str, str, str]]]]:
        """``(device, [(other, port here, port there)])`` for each device that
        answered now; one that did not is left out, and keeps what it said."""
        ...


def keep(
    db: Session,
    *,
    tenant_id: UUID,
    reporter: str,
    seen: Sequence[tuple[str, str, str]],
    now: datetime,
) -> int:
    """Replace what one device reports."""
    db.execute(
        delete(ReportedLink).where(
            ReportedLink.tenant_id == tenant_id,
            ReportedLink.reporter_ref == reporter[:200],
        )
    )
    # what a device says is text from outside: trimmed to size, one row a port
    held: dict[tuple[str, str], str] = {}
    for other, port, far in seen:
        key = (other.strip()[:200], port.strip()[:120])
        if key[0] and key[0] != reporter:
            held.setdefault(key, far.strip()[:120])
    for (other, port), far in held.items():
        db.add(
            ReportedLink(
                id=uuid4(),
                tenant_id=tenant_id,
                reporter_ref=reporter[:200],
                other_ref=other,
                reporter_port=port,
                other_port=far,
                seen_at=now,
            )
        )
    db.flush()
    return len(held)


def read_reported_links(sessions: Any, scope: object, context: Any) -> JobOutcome:
    tenant_id = context.tenant_id
    if tenant_id is None:
        raise ValueError("an organisation's job without its organisation")
    try:
        entries = active_contributions(NEIGHBOURS)
    except ContributionError:
        entries = ()
    now = datetime.now(UTC)
    kept = 0
    for entry in entries:
        found = list(entry.target.neighbours(sessions, tenant_id))  # type: ignore[attr-defined]
        with sessions.transaction() as db:
            for reporter, seen in found:
                kept += keep(
                    db,
                    tenant_id=tenant_id,
                    reporter=reporter,
                    seen=seen,
                    now=now,
                )
    return JobOutcome(detail=f"reported {kept}", counters={"reported": kept})


def _between(rows: Sequence[Any], one: str, other: str) -> list[Any]:
    return [r for r in rows if {r.left_ref, r.right_ref} == {one, other}]


def _ports_differ(link: Any, reporter: str, port: str, far: str) -> bool:
    """Both sides name a port and the names are not the same."""
    here, there = (
        (link.left_port_name, link.right_port_name)
        if link.left_ref == reporter
        else (link.right_port_name, link.left_port_name)
    )
    return any(
        said and held and said.casefold() != held.casefold()
        for said, held in ((port, here), (far, there))
    )


def against_records(
    db: Session, tenant_id: UUID, ids: Sequence[UUID]
) -> Mapping[UUID, str]:
    """For each reported link: what the records say about it."""
    rows = db.scalars(
        select(ReportedLink).where(
            ReportedLink.tenant_id == tenant_id, ReportedLink.id.in_(list(ids))
        )
    ).all()
    refs = [ref for row in rows for ref in (row.reporter_ref, row.other_ref)]
    links = db.scalars(
        select(Link).where(
            Link.tenant_id == tenant_id,
            Link.state != LinkState.WITHDRAWN.value,
            or_(Link.left_ref.in_(refs), Link.right_ref.in_(refs)),
        )
    ).all()
    said: dict[UUID, str] = {}
    for row in rows:
        found = _between(links, row.reporter_ref, row.other_ref)
        if not found:
            said[row.id] = "Not in the records"
        elif all(
            _ports_differ(link, row.reporter_ref, row.reporter_port, row.other_port)
            for link in found
        ):
            said[row.id] = "Recorded on another port"
        else:
            said[row.id] = "Recorded"
    return said


def reported_of(
    db: Session, tenant_id: UUID, ids: Sequence[UUID]
) -> Mapping[UUID, str]:
    """For each recorded link: whether a device at either end reports it."""
    links = db.scalars(
        select(Link).where(
            Link.tenant_id == tenant_id,
            Link.id.in_(list(ids)),
            Link.state != LinkState.WITHDRAWN.value,
        )
    ).all()
    ends = [ref for link in links for ref in (link.left_ref, link.right_ref)]
    rows = db.scalars(
        select(ReportedLink).where(
            ReportedLink.tenant_id == tenant_id, ReportedLink.reporter_ref.in_(ends)
        )
    ).all()
    reporting = {row.reporter_ref for row in rows}
    pairs = {frozenset((row.reporter_ref, row.other_ref)) for row in rows}
    said: dict[UUID, str] = {}
    for link in links:
        if frozenset((link.left_ref, link.right_ref)) in pairs:
            said[link.id] = "Reported by the devices"
        elif {link.left_ref, link.right_ref} & reporting:
            said[link.id] = "Not in what the devices report"
        else:
            said[link.id] = "No report from either end"
    return said


__all__ = [
    "NEIGHBOURS",
    "Neighbours",
    "against_records",
    "keep",
    "read_reported_links",
    "reported_of",
]
