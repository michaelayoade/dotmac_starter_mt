"""A service's state on a past day, from its own dated lines. Where the lines
don't say, the answer is that it isn't known, with the reason; nothing is taken
from how the service stands today."""

from __future__ import annotations

import enum
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from uuid import UUID

from dotmac_kernel.display import settings_display
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_services.contracts import ServiceStatus
from dotmac_services.models import ServiceInstance, ServiceLifecycleEvent


class DayState(enum.StrEnum):
    ORDERED = "ordered"
    RUNNING = "running"
    PAUSED = "paused"
    SUSPENDED = "suspended"
    ENDED = "ended"


class Unknown(enum.StrEnum):
    NO_LINE = "no_line"
    A_LINE_IS_MISSING = "a_line_is_missing"
    BEFORE_THE_FIRST_LINE = "before_the_first_line"
    RECORDED_LATER = "recorded_later"


_SAID = {
    ServiceStatus.ORDERED: DayState.ORDERED,
    ServiceStatus.ACTIVE: DayState.RUNNING,
    ServiceStatus.PAUSED: DayState.PAUSED,
    ServiceStatus.SUSPENDED: DayState.SUSPENDED,
    ServiceStatus.TERMINATED: DayState.ENDED,
}


@dataclass(frozen=True, slots=True)
class OnDay:
    """``state`` is None where it isn't known; ``unknown`` then says why."""

    service_id: UUID
    subscription_id: UUID | None
    state: DayState | None
    unknown: Unknown | None = None


def _aware(moment: datetime) -> datetime:
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _read(
    lines: Sequence[Any], status: ServiceStatus, created: datetime, end: datetime
) -> ServiceStatus | Unknown:
    """``lines``: ``(from, to, at)`` of one service, oldest first; ``end``: the
    first moment after the day."""
    before = [line for line in lines if _aware(line[2]) < end]
    after = lines[len(before) :]
    if not before:
        if _aware(created) >= end:
            return Unknown.RECORDED_LATER
        if not after:
            never = status == ServiceStatus.ORDERED
            return status if never else Unknown.NO_LINE
        first = after[0][0]
        ordered = first == ServiceStatus.ORDERED
        return first if ordered else Unknown.BEFORE_THE_FIRST_LINE
    held = before[-1][1]
    # the next line, or today's state where there is none, has to start from it
    following = after[0][0] if after else status
    return held if following == held else Unknown.A_LINE_IS_MISSING


_PART = 10_000


def states_on(
    db: Session,
    tenant_id: UUID,
    day: date,
    *,
    service_ids: Sequence[UUID] | None = None,
    subscription_ids: Sequence[UUID] | None = None,
) -> list[OnDay]:
    """The state at the end of ``day``, as the company counts days, of the named
    services, or of the services of the named subscriptions. A service or
    subscription that isn't here has no row. A day ahead is refused; today is
    answered as it stands."""
    if (service_ids is None) == (subscription_ids is None):
        raise ValueError("name services or subscriptions")
    zone = settings_display(db, tenant_id).timezone
    end = datetime.combine(day + timedelta(days=1), time(), tzinfo=zone)
    end = end.astimezone(UTC)
    if day > datetime.now(zone).date():
        raise ValueError("the day hasn't come")
    by_service = service_ids is not None
    column = ServiceInstance.id if by_service else ServiceInstance.subscription_id
    named = service_ids if service_ids is not None else subscription_ids or ()
    wanted = list(dict.fromkeys(named))
    found: list[OnDay] = []
    # in parts: the database takes only so many values in one question
    for start in range(0, len(wanted), _PART):
        part = column.in_(wanted[start : start + _PART])
        found += _states(db, tenant_id, part, end)
    return found


def _states(db: Session, tenant_id: UUID, asked: Any, end: datetime) -> list[OnDay]:
    services = db.execute(
        select(
            ServiceInstance.id,
            ServiceInstance.subscription_id,
            ServiceInstance.status,
            ServiceInstance.created_at,
        ).where(ServiceInstance.tenant_id == tenant_id, asked)
    ).all()
    lines: dict[UUID, list[Any]] = {row.id: [] for row in services}
    for line in db.execute(
        select(
            ServiceLifecycleEvent.from_status,
            ServiceLifecycleEvent.to_status,
            ServiceLifecycleEvent.occurred_at,
            ServiceLifecycleEvent.service_id,
        )
        .join(
            ServiceInstance,
            (ServiceInstance.tenant_id == ServiceLifecycleEvent.tenant_id)
            & (ServiceInstance.id == ServiceLifecycleEvent.service_id),
        )
        .where(
            ServiceLifecycleEvent.tenant_id == tenant_id,
            asked,
            # a device change keeps the state and says nothing about it
            ServiceLifecycleEvent.from_status != ServiceLifecycleEvent.to_status,
        )
        .order_by(ServiceLifecycleEvent.occurred_at, ServiceLifecycleEvent.created_at)
    ):
        lines[line.service_id].append(line)
    found = []
    for row in services:
        answer = _read(lines[row.id], row.status, row.created_at, end)
        known = isinstance(answer, ServiceStatus)
        found.append(
            OnDay(
                row.id,
                row.subscription_id,
                _SAID[answer] if known else None,
                None if known else answer,
            )
        )
    return found


__all__ = ["DayState", "OnDay", "Unknown", "states_on"]
