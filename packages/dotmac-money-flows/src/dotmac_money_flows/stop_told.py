"""From when a service that is unpaid may be stopped: its customer was told.

A stop comes only when the message was handed over and the setting's full days
have passed since, or when nobody could be reached at all for the set days.
Whoever warns answers at ``money_flows.stop_told``; nothing here writes."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any, Final, Protocol
from uuid import UUID

from dotmac_kernel.contributions import active_contributions
from dotmac_kernel.point_calls import say_missing
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_money_flows.service_stops import ServiceStopMark

STOP_TOLD_POINT: Final = "money_flows.stop_told"


class StopTold(Protocol):
    def free_from(
        self,
        db: Session,
        tenant_id: UUID,
        service_ref: str,
        *,
        stops_on: date | None,
        since: datetime | None,
        days: int,
        unreached_days: int,
        now: datetime,
    ) -> datetime | None:
        """From when this service may stop, as far as this module told anybody.
        ``stops_on``: the day of the notice the run gave, if it gave one;
        ``since``: what was handed over before it doesn't count; ``days``: the
        full days after a notice; ``unreached_days``: after so many days of
        failing to reach anybody it stops all the same, 0 never. ``None``: not
        told."""
        ...


def _ports() -> list[Any]:
    say_missing(STOP_TOLD_POINT)
    return [
        found.target  # type: ignore[attr-defined]
        for found in active_contributions(STOP_TOLD_POINT)
    ]


def aware(moment: datetime) -> datetime:
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def free_from(
    db: Session,
    tenant_id: UUID,
    service_ref: str,
    *,
    stops_on: date | None,
    since: datetime | None,
    days: int,
    unreached_days: int,
    now: datetime,
) -> datetime | None:
    """The earliest answer; None from all: not told."""
    found = [
        aware(answer)
        for port in _ports()
        if (
            answer := port.free_from(
                db,
                tenant_id,
                service_ref,
                stops_on=stops_on,
                since=None if since is None else aware(since),
                days=days,
                unreached_days=unreached_days,
                now=now,
            )
        )
        is not None
    ]
    return min(found, default=None)


def stops_unheard(db: Session, tenant_id: UUID) -> dict[str, datetime]:
    """Services that are not stopped though the run gave their notice, and whose
    customer nothing reached; with the start of that notice."""
    marks = db.scalars(
        select(ServiceStopMark).where(
            ServiceStopMark.tenant_id == tenant_id,
            ServiceStopMark.told.is_(False),
            ServiceStopMark.stops_on.is_not(None),
        )
    ).all()
    now = datetime.now(UTC)
    return {
        mark.service_ref: aware(mark.created_at)
        for mark in marks
        # without the unreached rule, an answer means somebody was told
        if free_from(
            db,
            tenant_id,
            mark.service_ref,
            stops_on=mark.stops_on,
            since=mark.created_at,
            days=0,
            unreached_days=0,
            now=now,
        )
        is None
    }


__all__ = ["STOP_TOLD_POINT", "StopTold", "free_from", "stops_unheard"]
