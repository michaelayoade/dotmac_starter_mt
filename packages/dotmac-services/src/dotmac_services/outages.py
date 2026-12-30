"""Which services an outage hits. The outage is another module's record, named
by its id; services are found by what they are served from."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from dotmac_kernel.display import company_zone
from dotmac_kernel.identity import normalize_serial
from dotmac_kernel.records import RelationSpec
from dotmac_kernel.settings_resolver import resolve_value
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_services import ports
from dotmac_services.models import ServiceInstance, ServiceOutage
from dotmac_services.settings import OUTAGE_WORDS

#: On the outage's page, when whoever keeps outages is installed beside this.
ON_OUTAGE = RelationSpec(
    key="services_hit",
    label=LocalizedText("services.of_outage", "Services hit"),
    of="incident",
    list_code="services.service_outage",
    filter="incident_id",
)
#: On a service's page and a customer's: what hits them now.
HERE_NOW = tuple(
    RelationSpec(
        key=f"outage_now_{of}",
        label=LocalizedText("services.outage_here", "Outage here now"),
        of=of,
        list_code="services.service_outage",
        filter=f"{of}_id",
        filters={"state": "now"},
        columns=("summary", "started_at"),
    )
    for of in ("service", "customer")
)


def now_for(db: Session, tenant_id: UUID, customer_id: UUID) -> list[ServiceOutage]:
    """The outages hitting a customer's services now, oldest first. For a page
    of another module about that customer: who (``service_id``), since when
    (``started_at``), what staff wrote (``summary``) and what the customer may
    read (``said``). No end is expected: whoever keeps outages records none."""
    return list(
        db.scalars(
            select(ServiceOutage)
            .where(
                ServiceOutage.tenant_id == tenant_id,
                ServiceOutage.customer_id == customer_id,
                ServiceOutage.ended_at.is_(None),
            )
            .order_by(ServiceOutage.started_at, ServiceOutage.id)
        )
    )


def _for_staff(
    db: Session,
    tenant_id: UUID,
    customer_ids: set[UUID],
    holds: Callable[[str], bool],
) -> dict[UUID, str]:
    """Since when each of these customers is hit, and what staff wrote. Nothing
    to who may not see outages."""
    if not holds("services.service_outage.read"):
        return {}
    found: dict[UUID, str] = {}
    for customer in customer_ids:
        rows = now_for(db, tenant_id, customer)
        if rows:
            first = rows[0]
            began = first.started_at
            if began.tzinfo is None:
                began = began.replace(tzinfo=UTC)
            began = began.astimezone(company_zone(db, tenant_id))
            found[customer] = f"{began:%Y-%m-%d %H:%M}: {first.summary}"
    return found


def _for_customer(
    db: Session, tenant_id: UUID, customer_ids: set[UUID]
) -> list[tuple[datetime, str]]:
    """Each outage on these accounts once, in the words meant for the customer:
    never what staff wrote."""
    found = {
        (row.started_at, row.said or "A fault is known on your service")
        for customer in customer_ids
        for row in now_for(db, tenant_id, customer)
    }
    return sorted(found)


@dataclass(frozen=True)
class _Said:
    """What a ticket asks of the module that keeps outages."""

    for_staff: Callable[..., dict[UUID, str]] = _for_staff
    for_customer: Callable[..., list[tuple[datetime, str]]] = _for_customer


SAID = _Said()


def _rows(db: Session, tenant_id: UUID, incident_id: UUID) -> list[ServiceOutage]:
    return list(
        db.scalars(
            select(ServiceOutage).where(
                ServiceOutage.tenant_id == tenant_id,
                ServiceOutage.incident_id == incident_id,
            )
        )
    )


def _behind(db: Session, tenant_id: UUID, refs: Sequence[str]) -> list[tuple]:
    """``(service, customer)`` of the running services behind these."""
    ids = []
    for ref in refs:
        try:
            ids.append(UUID(ref))
        except ValueError:
            continue
    return db.execute(
        select(ServiceInstance.id, ServiceInstance.customer_id).where(
            ServiceInstance.tenant_id == tenant_id,
            ServiceInstance.activated_at.is_not(None),
            ServiceInstance.terminated_at.is_(None),
            ServiceInstance.served_from_ref.in_(refs)
            | func.upper(func.trim(ServiceInstance.device_ref)).in_(
                [normalize_serial(str(ref)) for ref in refs]
            )
            | ServiceInstance.id.in_(ids),
        )
    ).all()


def _words(db: Session, tenant_id: UUID) -> str:
    said = resolve_value(db, OUTAGE_WORDS.domain, OUTAGE_WORDS.key, tenant_id=tenant_id)
    return str(said or OUTAGE_WORDS.default)[:240]


def record_hit(
    db: Session,
    tenant_id: UUID,
    incident_id: UUID,
    refs: Sequence[str],
    *,
    summary: str,
    since: datetime,
) -> list[UUID]:
    """Add the running services behind these devices, sites or services; answer
    the customers not hit by this outage before."""
    if not refs:
        return []
    found = _behind(db, tenant_id, refs)
    words = _words(db, tenant_id)
    before = _rows(db, tenant_id, incident_id)
    named = {row.service_id for row in before}
    known = {row.customer_id for row in before}
    new: dict[UUID, None] = {}
    for service_id, customer_id in found:
        if service_id in named:
            continue
        db.add(
            ServiceOutage(
                tenant_id=tenant_id,
                incident_id=incident_id,
                service_id=service_id,
                customer_id=customer_id,
                summary=summary[:240],
                said=words,
                started_at=since,
            )
        )
        if customer_id is not None and customer_id not in known:
            new[customer_id] = None
    db.flush()
    return list(new)


def end_hit(
    db: Session, tenant_id: UUID, incident_id: UUID, *, at: datetime
) -> list[UUID]:
    """End what is still open; answer the customers whose part ended now."""
    ended: dict[UUID, None] = {}
    for row in _rows(db, tenant_id, incident_id):
        if row.ended_at is not None:
            continue
        row.ended_at = at
        if row.customer_id is not None:
            ended[row.customer_id] = None
    db.flush()
    return list(ended)


class ForOutages:
    """What answers ``network_assurance.who_is_hit``."""

    def hit(
        self,
        db: Session,
        tenant_id: UUID,
        incident_id: UUID,
        refs: Sequence[str],
        *,
        summary: str,
        since: datetime,
    ) -> list[UUID]:
        return record_hit(
            db, tenant_id, incident_id, refs, summary=summary, since=since
        )

    def would_hit(
        self, db: Session, tenant_id: UUID, refs: Sequence[str]
    ) -> tuple[int, str]:
        customers = {customer_id for _, customer_id in _behind(db, tenant_id, refs)}
        return len(customers), _words(db, tenant_id)

    def over(
        self, db: Session, tenant_id: UUID, incident_id: UUID, *, at: datetime
    ) -> list[UUID]:
        return end_hit(db, tenant_id, incident_id, at=at)

    def people(self, db: Session, tenant_id: UUID, customer_id: UUID) -> list[UUID]:
        return ports.people_of(db, tenant_id, customer_id)


__all__ = [
    "HERE_NOW",
    "ON_OUTAGE",
    "SAID",
    "ForOutages",
    "end_hit",
    "now_for",
    "record_hit",
]
