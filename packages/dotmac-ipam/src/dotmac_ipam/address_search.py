"""Which services an address is, or on a day was, assigned to: what a search
that starts with an address asks here. Reading only."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from ipaddress import ip_address
from uuid import UUID

from dotmac_kernel.display import company_zone
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from dotmac_ipam.contracts import EVENT_ADDRESS_ASSIGNED, EVENT_ASSIGNMENT_RELEASED
from dotmac_ipam.models import IpamEvent, IPAssignment, IPv4Address, IPv6Address

RIGHT = "ipam.ip_address.read"


def asked(words: str) -> tuple[str, date | None] | None:
    """The address and day typed, or ``None`` for words that are no address."""
    parts = words.split()
    if len(parts) == 3 and parts[1].lower() == "on":
        del parts[1]
    if not 1 <= len(parts) <= 2:
        return None
    try:
        address = str(ip_address(parts[0]))
        day = date.fromisoformat(parts[1]) if len(parts) == 2 else None
    except ValueError:
        return None
    return address, day


def _aware(moment: datetime) -> datetime:
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _away_all_day(
    db: Session, tenant_id: UUID, row: IPAssignment, start: datetime, end: datetime
) -> bool:
    """A released address given to the same service again keeps one row, so the
    time in between is read from the events."""
    released: datetime | None = None
    for kind, payload, at in db.execute(
        select(IpamEvent.event_type, IpamEvent.payload, IpamEvent.occurred_at)
        .where(
            IpamEvent.tenant_id == tenant_id,
            IpamEvent.aggregate_ref == f"subscription:{row.subscription_id}",
            IpamEvent.event_type.in_(
                (EVENT_ADDRESS_ASSIGNED, EVENT_ASSIGNMENT_RELEASED)
            ),
        )
        .order_by(IpamEvent.occurred_at)
    ):
        if payload.get("assignment_id") != str(row.id):
            continue
        if kind == EVENT_ASSIGNMENT_RELEASED:
            released = _aware(at)
        elif released is not None:
            if released <= start and _aware(at) >= end:
                return True
            released = None
    return False


def services_at_address(
    db: Session, tenant_id: UUID, words: str, limit: int
) -> list[tuple[UUID, str]]:
    """The services that hold the address typed (on the day typed, if one is),
    each with the words to show; at most ``limit`` assignments are read.

    Asks no right: the caller asks ``RIGHT`` before it calls this
    (``dotmac_customers.found_by.found`` does, for the customer search)."""
    found = asked(words)
    if found is None:
        return []
    address, day = found
    version6 = ":" in address
    model = IPv6Address if version6 else IPv4Address
    column = IPAssignment.ipv6_address_id if version6 else IPAssignment.ipv4_address_id
    query = (
        select(IPAssignment)
        .join(model, (model.id == column) & (model.tenant_id == tenant_id))
        .where(
            IPAssignment.tenant_id == tenant_id,
            model.address == address,
            IPAssignment.subscription_id.is_not(None),
        )
        .order_by(IPAssignment.created_at.desc())
    )
    if day is None:
        query = query.where(IPAssignment.is_active.is_(True))
        rows = list(db.scalars(query.limit(limit)))
    else:
        start = datetime.combine(day, time.min, company_zone(db, tenant_id))
        end = start + timedelta(days=1)
        query = query.where(
            IPAssignment.created_at < end,
            or_(IPAssignment.is_active.is_(True), IPAssignment.released_at > start),
        )
        rows = [
            row
            for row in db.scalars(query.limit(limit))
            if not _away_all_day(db, tenant_id, row, start, end)
        ]
    holders = {row.subscription_id for row in rows}
    said = f"IP {address}" + ("" if day is None else f" on {day.isoformat()}")
    return [(service, said) for service in holders]
