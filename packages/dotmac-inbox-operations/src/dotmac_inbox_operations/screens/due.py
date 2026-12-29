"""A transfer nobody answered in time goes back."""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime
from functools import cache
from typing import Any
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.jobs import JobOutcome
from sqlalchemy.orm import Session

from dotmac_inbox_operations.contracts import (
    ExpireTransferRequests,
    SettleOfflineDispositions,
)
from dotmac_inbox_operations.screens.assignment import give_back, held_from, staff
from dotmac_inbox_operations.screens.members import in_queue, keeps
from dotmac_inbox_operations.screens.timers import (
    present_for,
    remind,
    tell_handed_back,
    tell_places,
)
from dotmac_inbox_operations.screens.work import dispatch, route_new
from dotmac_inbox_operations.sessions import settle_offline_dispositions
from dotmac_inbox_operations.transfers import expire_transfer_requests


def hand_back(db: Session, tenant_id: UUID, now: datetime) -> int:
    """What is held by somebody who is not in its queue today goes back, and
    both the person and the queue are told."""
    given = give_back(
        db,
        tenant_id,
        held_from(db, tenant_id),
        lambda queue, person: keeps(db, tenant_id, queue, person),
        now,
    )
    if not given:
        return 0
    people = [person for person, _ in staff(db, tenant_id)]
    inside = cache(
        lambda queue: tuple(p for p in people if in_queue(db, tenant_id, queue, p))
    )
    numbers: Counter[UUID] = Counter()
    for row in given:
        # who held it, and who is in the queue now: each counted once
        numbers.update({UUID(row.agent_reference), *inside(row.queue_id)})
    tell_handed_back(db, tenant_id, numbers, now)
    return len(given)


def route_job(sessions: Any, scope: object, context: Any) -> JobOutcome:
    tenant_id = context.tenant_id
    if tenant_id is None:
        raise ValueError("an organisation's job without its organisation")
    now = datetime.now(UTC)
    with sessions.transaction() as db:
        left = hand_back(db, tenant_id, now)
        routed = route_new(db, tenant_id, now)
        given = dispatch(db, tenant_id, now)
        reminded = remind(db, tenant_id, now)
        placed = tell_places(db, tenant_id, now)
    return JobOutcome(
        counters={
            "routed": routed,
            "assigned": given,
            "reminded": reminded,
            "told_their_place": placed,
            "given_back_by_leavers": left,
        }
    )


def run_job(sessions: Any, scope: object, context: Any) -> JobOutcome:
    tenant_id = context.tenant_id
    if tenant_id is None:
        raise ValueError("an organisation's job without its organisation")
    with sessions.transaction() as db:
        expired = expire_transfer_requests(
            db,
            scope=TenantScope(tenant_id),
            command=ExpireTransferRequests(datetime.now(UTC), 500),
        )
        now = datetime.now(UTC)
        settled = settle_offline_dispositions(
            db,
            scope=TenantScope(tenant_id),
            command=SettleOfflineDispositions(
                now, now - present_for(db, tenant_id), 500
            ),
        )
    return JobOutcome(
        counters={"expired": len(expired), "given_back": len(settled.requeued)}
    )
