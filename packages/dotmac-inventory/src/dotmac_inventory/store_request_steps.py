"""The steps of a request to the store: what each asks before it is taken."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

from dotmac_kernel.commands import Locked
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.record_actions import Act, Step, actions_of
from sqlalchemy import select
from sqlalchemy.orm import Session, object_session

from dotmac_inventory import store_request
from dotmac_inventory.manifest import module
from dotmac_inventory.models import StoreRequest, StoreRequestLine


def _lines(db: Session, tenant_id: UUID, record_id: UUID) -> list[StoreRequestLine]:
    return list(
        db.scalars(
            select(StoreRequestLine)
            .where(
                StoreRequestLine.tenant_id == tenant_id,
                StoreRequestLine.request == record_id,
            )
            .order_by(StoreRequestLine.line)
        )
    )


def _also(
    db: Session, tenant_id: UUID, record_id: UUID
) -> Mapping[type, Iterable[UUID]]:
    return {StoreRequestLine: [x.id for x in _lines(db, tenant_id, record_id)]}


def _db(row: Any) -> Session:
    found = object_session(row)
    assert found is not None
    return found


def _missing(locked: Locked, row: Any) -> str | None:
    lines = list(locked.all(StoreRequestLine))
    return store_request.why_not_sent(_db(row), row, lines)


def _yours(locked: Locked, row: Any) -> str | None:
    if not store_request.may_touch(_db(row), row, str(locked.actor_id)):
        return "Somebody else asked for this."
    return None


def _submit_blocked(locked: Locked, row: Any) -> str | None:
    if not store_request.needs_approval(_db(row), row.tenant_id, row.asks_for):
        return 'No approval is needed: press "Send".'
    return _yours(locked, row) or _missing(locked, row)


def _send_blocked(locked: Locked, row: Any) -> str | None:
    if store_request.needs_approval(_db(row), row.tenant_id, row.asks_for):
        return 'It is approved first: press "Send for approval".'
    return _yours(locked, row) or _missing(locked, row)


def _goes(locked: Locked, row: Any, act: Act, now: datetime) -> Sequence[Any]:
    """Says which application is asked; on "send" and "approve", when."""
    db = _db(row)
    chosen = str(act.values.get("ask_of") or "")
    row.application = store_request.application_of(
        db, row, list(locked.all(StoreRequestLine)), chosen
    )
    if why := store_request.why_not_store(db, row, row.application):
        raise ConflictError(why, code="blocked")
    return []


def _sent(locked: Locked, row: Any, act: Act, now: datetime) -> Sequence[Any]:
    _goes(locked, row, act, now)
    row.sent_at = now
    return []


def _ask_blocked(locked: Locked, row: Any) -> str | None:
    if row.withdraw_reason:  # asked once, and it went on
        return "It was asked already, and goes on."
    return _yours(locked, row)


def _asked_back(locked: Locked, row: Any, act: Act, now: datetime) -> Sequence[Any]:
    """Keeps why. What was heard stays: "done" or "refused" heard and not yet
    followed is not sent a second time, so the job still finds it here."""
    row.withdraw_reason = str(act.reason).strip()[:300]
    return []


STORE_REQUEST_ACTIONS = actions_of(
    StoreRequest,
    module=module,
    steps={
        "submit": Step(also=_also, blocked=_submit_blocked, rule=_goes),
        "send": Step(also=_also, blocked=_send_blocked, rule=_sent),
        "approve": Step(also=_also, blocked=_missing, rule=_sent),
        "withdraw": Step(blocked=_yours),
        "ask_withdraw": Step(blocked=_ask_blocked, rule=_asked_back),
    },
)


__all__ = ["STORE_REQUEST_ACTIONS"]
