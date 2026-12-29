"""A sent request that nobody at the other application has taken: silence is
shown to the asker and on App health, and is never treated as an answer."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from dotmac_kernel.app_health import (
    NOT_WORKING,
    HealthContext,
    HealthLine,
    HealthSection,
    aware,
)
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import select

from dotmac_inventory.models import StoreRequest, StoreRequestStatus
from dotmac_inventory.settings import STORE_NOT_TAKEN_DAYS

NOT_TAKEN = "Not taken there yet."
#: What was last heard, as a page says it.
ANSWERS = {
    "taken": "Taken",
    "approved": "Approved",
    "part_done": "Partly done",
    "done": "Done",
    "refused": "Refused",
    "withdrawn": "Withdrawn",
    "kept": "Not withdrawn: it goes on",
}


def waiting(db: Any, tenant_id: UUID, at: datetime) -> list[tuple[UUID, str, datetime]]:
    """Sent longer ago than the setting says, and nothing heard."""
    days = int(resolve(db, STORE_NOT_TAKEN_DAYS, tenant_id=tenant_id))
    before = at - timedelta(days=days)
    rows = db.execute(
        select(StoreRequest.id, StoreRequest.number, StoreRequest.sent_at).where(
            StoreRequest.tenant_id == tenant_id,
            StoreRequest.status == StoreRequestStatus.SENT,
            StoreRequest.answer_state.is_(None),
            StoreRequest.sent_at.is_not(None),
        )
    )
    return [
        (record_id, str(number), aware(sent))
        for record_id, number, sent in rows
        if aware(sent) < before
    ]


def column(db: Any, scope: Any, ids: Iterable[UUID], viewer: Any) -> dict[UUID, str]:
    """The answer of each in words; silence after the set time is said too."""
    wanted = list(ids)
    silent = {x for x, _, _ in waiting(db, scope.tenant_id, datetime.now(UTC))}
    out = {x: NOT_TAKEN for x in wanted if x in silent}
    heard = db.execute(
        select(StoreRequest.id, StoreRequest.answer_state).where(
            StoreRequest.tenant_id == scope.tenant_id,
            StoreRequest.id.in_(wanted),
            StoreRequest.answer_state.is_not(None),
        )
    )
    out.update((x, ANSWERS.get(str(state), str(state))) for x, state in heard)
    return out


def _lines(context: HealthContext) -> list[HealthLine]:
    assert context.tenant_id is not None
    return [
        HealthLine(number, NOT_TAKEN, NOT_WORKING, since=sent)
        for _, number, sent in waiting(context.db, context.tenant_id, datetime.now(UTC))
    ]


SECTION = HealthSection(
    "inventory.store_requests",
    LocalizedText("inventory.health.store_requests", "Requests nobody has taken"),
    _lines,
    order=80,
    alarm="workday",
)

__all__ = ["ANSWERS", "NOT_TAKEN", "SECTION", "column", "waiting"]
