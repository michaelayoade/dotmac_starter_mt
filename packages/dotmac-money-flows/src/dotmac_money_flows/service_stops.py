"""What has been said to whoever stops services, one mark per service that waits
for money. A service may be stopped anew only where the link runs and its stop
was sent: not while stops are switched off, and not during the notice that is
given after they are switched on again (``service_stops_link``).
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime
from typing import Any
from uuid import UUID

from dotmac_billing import SETUP_CHANGE
from dotmac_kernel.contributions import active_contributions, followers, link_on
from dotmac_kernel.display import company_day
from dotmac_kernel.lists import ListContext
from dotmac_kernel.models import Base, Tenant, TimestampMixin, uuid_pk
from dotmac_kernel.namespaces import schema_table_args
from dotmac_kernel.point_calls import say_missing
from dotmac_kernel.waiting import MINE, MyTeam, WorkItem, WorkRows
from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    String,
    UniqueConstraint,
    Uuid,
    func,
    inspect,
    select,
)
from sqlalchemy.orm import Mapped, Session, mapped_column

from dotmac_money_flows.charging_switch import CHARGE_BLOCKERS, shut_by_code
from dotmac_money_flows.events import STOP_PLANNED
from dotmac_money_flows.models import SCHEMA, FundedChargeInstance

LINK: str = "money_flows_service_stops"
TABLE: str = "service_stop_marks"
_TENANT_ID = inspect(Tenant).local_table.c.id


class ServiceStopMark(TimestampMixin, Base):
    __tablename__ = TABLE
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name=f"uq_{TABLE}_tenant_id_id"),
        UniqueConstraint("tenant_id", "service_ref", name=f"uq_{TABLE}_service"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(_TENANT_ID, ondelete="CASCADE"), nullable=False
    )
    service_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    #: The stop was sent. Otherwise notice was given for ``stops_on``.
    told: Mapped[bool] = mapped_column(Boolean, nullable=False)
    stops_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    #: When the run last found the notice standing.
    seen_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


def mark_of(db: Session, tenant_id: UUID, service_ref: str) -> ServiceStopMark | None:
    return db.scalar(
        select(ServiceStopMark).where(
            ServiceStopMark.tenant_id == tenant_id,
            ServiceStopMark.service_ref == service_ref,
        )
    )


def may_stop_service(db: Session, tenant_id: UUID, service_ref: str) -> bool:
    """Whether a service that is off for money may be stopped now. Asked by
    whoever stops by looking, beside `funded_charge.service_access`. It says
    nothing about starting one again: that follows ``service_access`` alone."""
    if shut_by_code(db) is not None or not link_on(db, tenant_id, LINK):
        return False
    mark = mark_of(db, tenant_id, service_ref)
    return mark is not None and mark.told


def untold(db: Session, tenant_id: UUID) -> tuple[int, date | None]:
    """How many services wait for money without their stop, and since which
    day the longest of them."""
    told = select(ServiceStopMark.service_ref).where(
        ServiceStopMark.tenant_id == tenant_id, ServiceStopMark.told.is_(True)
    )
    count, oldest = db.execute(
        select(
            func.count(FundedChargeInstance.service_ref.distinct()),
            func.min(FundedChargeInstance.created_at),
        ).where(
            FundedChargeInstance.tenant_id == tenant_id,
            FundedChargeInstance.state == "pending",
            FundedChargeInstance.paid_from.is_(None),
            FundedChargeInstance.service_ref.is_not(None),
            FundedChargeInstance.service_ref.not_in(told),
        )
    ).one()
    return count, None if oldest is None else company_day(db, tenant_id, oldest)


def stops_apply(db: Session, tenant_id: UUID) -> bool:
    """Whether an unpaid prepaid charge stops anything here: the link is there
    and on. What would wait for a message before a stop asks this first."""
    return link_on(db, tenant_id, LINK)


def _stop_message_cannot_go(db: Session, tenant_id: UUID) -> str | None:
    """The words of the charge blockers that are about stop messages; None:
    every such message can go."""
    say_missing(CHARGE_BLOCKERS)
    said = [
        why
        for found in active_contributions(CHARGE_BLOCKERS)
        if getattr(port := found.target, "about_stop_messages", False)  # type: ignore[attr-defined]
        and (why := port.why_not(db, tenant_id))
    ]
    return " ".join(said) or None


def _nothing_stops(
    ctx: ListContext, view: str, holds: Callable[[Any], bool], team: MyTeam
) -> list[WorkItem]:
    """Stops are on and none can be made, the code shutting them or no notice
    going: said, so that somebody sees why the services that wait stay on."""
    if view != MINE or not link_on(ctx.db, ctx.tenant_id, LINK):
        return []
    count, since = untold(ctx.db, ctx.tenant_id)
    if not count:
        return []
    why = shut_by_code(ctx.db) or (
        _stop_message_cannot_go(ctx.db, ctx.tenant_id)
        if followers(STOP_PLANNED)
        else "services sends no messages here, so no notice can be given"
    )
    if why is None:
        return []
    return [
        WorkItem(
            source=NOTHING_STOPS.code,
            record_id=NOTHING_STOPS.code,
            title=f"{count} services unpaid since {since} are not stopped: {why}",
            kind="Unpaid services",
            held=view,
        )
    ]


NOTHING_STOPS = WorkRows(
    "money_flows.stops_without_notice", _nothing_stops, right=SETUP_CHANGE
)


__all__ = [
    "LINK",
    "NOTHING_STOPS",
    "ServiceStopMark",
    "mark_of",
    "may_stop_service",
    "stops_apply",
    "untold",
]
