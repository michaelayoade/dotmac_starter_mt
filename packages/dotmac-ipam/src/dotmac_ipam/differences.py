"""The consistency check, kept as a list, and the two repairs that need
nobody's judgement. The look only reports; a person presses Repair."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, Final
from uuid import UUID, uuid4

from dotmac_kernel import record_kind
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.jobs import JobOutcome
from dotmac_kernel.lists import ActionRefused, ListContext
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_ipam.acts import CHANGE, word
from dotmac_ipam.allocator import _mark_primary
from dotmac_ipam.contracts import ConsistencyFinding, ReleaseAssignment
from dotmac_ipam.models import IPAssignment, IpDifference, IPv4Address, IPv6Address
from dotmac_ipam.queries import audit_consistency
from dotmac_ipam.service import release_assignment

RELEASE: Final = "Take the address back: nobody holds it"
PRIMARY: Final = "Make the oldest address the main one"
_GONE: Final = word("refused.difference_gone", "That is no longer so.")
_DECIDE: Final = word("refused.decide", "A person has to decide this one.")


def _repair_of(db: Session, tenant_id: UUID, found: ConsistencyFinding) -> str:
    if found.kind == "primary_ambiguous":
        return PRIMARY
    if found.kind == "active_unbound_assignment":
        row = db.get(IPAssignment, UUID(found.subject))
        if row is not None and row.tenant_id == tenant_id and not row.subscriber_id:
            return RELEASE
    return ""


def _first_of(db: Session, tenant_id: UUID, service_id: UUID) -> IPAssignment | None:
    """The oldest of a service's addresses: the one Repair makes the main one."""
    return db.scalar(
        select(IPAssignment)
        .where(
            IPAssignment.tenant_id == tenant_id,
            IPAssignment.subscription_id == service_id,
            IPAssignment.is_active.is_(True),
            IPAssignment.ipv4_address_id.is_not(None),
        )
        .order_by(IPAssignment.created_at, IPAssignment.id)
        .limit(1)
    )


def _address_of(db: Session, tenant_id: UUID, row: IPAssignment | None) -> str:
    if row is None:
        return ""
    for model, held in (
        (IPv4Address, row.ipv4_address_id),
        (IPv6Address, row.ipv6_address_id),
    ):
        if held is not None:
            found = db.scalar(
                select(model.address).where(
                    model.tenant_id == tenant_id, model.id == held
                )
            )
            return str(found or "")
    return ""


def _where(db: Session, tenant_id: UUID, found: ConsistencyFinding) -> str:
    """Which address and service, so that nobody presses without seeing what."""
    if found.kind == "active_unbound_assignment":
        row = db.get(IPAssignment, UUID(found.subject))
        if row is None or row.tenant_id != tenant_id:
            return found.detail
        held = f", customer {row.subscriber_id}" if row.subscriber_id else ""
        return f"{_address_of(db, tenant_id, row)}: no service{held}"
    if found.kind == "primary_ambiguous":
        first = _first_of(db, tenant_id, UUID(found.subject))
        address = _address_of(db, tenant_id, first)
        return f"service {found.subject}: {address} becomes the main address"
    return found.detail


def look(db: Session, *, tenant_id: UUID, now: datetime) -> int:
    """Bring the list to what the check finds now. Changes no address record."""
    found = {
        (f.kind, f.subject): f
        for f in audit_consistency(db, tenant_id=tenant_id).findings
    }
    held = {
        (row.kind, row.ref): row
        for row in db.scalars(
            select(IpDifference).where(IpDifference.tenant_id == tenant_id)
        )
    }
    for key, row in held.items():
        if key not in found:
            db.delete(row)
    for key, finding in found.items():
        row = held.get(key)
        if row is None:
            row = IpDifference(
                id=uuid4(),
                tenant_id=tenant_id,
                kind=finding.kind,
                ref=finding.subject[:120],
                found_at=now,
            )
            db.add(row)
        row.detail = _where(db, tenant_id, finding)[:200]
        row.repair = _repair_of(db, tenant_id, finding)
    db.flush()
    return len(found)


def look_job(db: Session, scope: Any, run_context: Any) -> JobOutcome:
    number = (
        look(db, tenant_id=scope.tenant_id, now=datetime.now(UTC))
        if isinstance(scope, TenantScope)
        else 0
    )
    return JobOutcome(detail=f"differences {number}", counters={"found": number})


def repair(db: Session, *, tenant_id: UUID, difference_id: UUID) -> None:
    row = db.get(IpDifference, difference_id)
    if row is None or row.tenant_id != tenant_id:
        raise ActionRefused(_GONE)
    # asked again now: a repair never acts on an old finding
    now_found = {
        (f.kind, f.subject): f
        for f in audit_consistency(db, tenant_id=tenant_id).findings
    }
    finding = now_found.get((row.kind, row.ref))
    # what the person saw is what is done: a changed row is looked at again
    if finding is None or _where(db, tenant_id, finding)[:200] != row.detail:
        raise ActionRefused(_GONE)
    what = _repair_of(db, tenant_id, finding)
    if what == RELEASE:
        release_assignment(
            db,
            tenant_id=tenant_id,
            command=ReleaseAssignment(UUID(row.ref), "nobody holds it"),
        )
    elif what == PRIMARY:
        first = _first_of(db, tenant_id, UUID(row.ref))
        if first is None:
            raise ActionRefused(_GONE)
        _mark_primary(db, tenant_id, UUID(row.ref), first.ipv4_address_id)
    else:
        raise ActionRefused(_DECIDE)
    db.delete(row)
    db.flush()


def _shows(ctx: ListContext, record_id: Any) -> list[tuple[Any, str | None]]:
    row = ctx.db.get(IpDifference, UUID(str(record_id)))
    if row is None or row.tenant_id != ctx.tenant_id:
        return []
    return [(word("shows.where", "Where"), row.detail)]


def _press(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    repair(ctx.db, tenant_id=ctx.tenant_id, difference_id=record_id)


REPAIR: Final = record_kind.action(
    "repair",
    word("action.repair", "Repair"),
    CHANGE,
    _press,
    confirm=word("confirm.repair", "Do what the row says?"),
    refusals=(_GONE, _DECIDE),
    shows=_shows,
)
