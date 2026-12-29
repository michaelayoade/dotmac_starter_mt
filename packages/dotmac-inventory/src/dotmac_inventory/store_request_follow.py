"""The step a heard answer calls for: finished, refused, or open again. A job
presses it, so that no flow writes a status."""

from __future__ import annotations

import logging
import sys
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.audit_record import running_job
from dotmac_kernel.commands import Key
from dotmac_kernel.datasets import STAFF
from dotmac_kernel.lists import ListContext
from dotmac_kernel.record_actions import carry_out
from sqlalchemy import select

from dotmac_inventory import store_request_steps as _steps  # noqa: F401  wires them
from dotmac_inventory.models import StoreRequest, StoreRequestStatus

logger = logging.getLogger(__name__)

FOLLOW_RIGHT: Final = "inventory.store_request.follow"


def step_for(status: str, heard: str | None) -> str | None:
    """The step that brings ``status`` to what was heard, if any."""
    if status == "sent":
        # "withdrawn" here: asked back, it went on, and ended after all
        return {
            "done": "finish",
            "refused": "refuse",
            "withdrawn": "withdrawn_there",
        }.get(str(heard))
    if status == "withdrawing":
        return {
            "withdrawn": "withdrawn_there",
            "refused": "withdrawn_there",
            "kept": "goes_on",
            "done": "finish",
        }.get(str(heard))
    # they opened a finished one again
    if status == "finished" and heard in ("taken", "approved", "part_done"):
        return "reopen"
    return None


def job(sessions: Any, scope: Any, run_context: Any) -> Any:
    """One save per request."""
    with sessions.transaction() as db:
        found = list(
            db.scalars(
                select(StoreRequest.id)
                .where(
                    StoreRequest.tenant_id == scope.tenant_id,
                    StoreRequest.status.in_(
                        (
                            StoreRequestStatus.SENT,
                            StoreRequestStatus.WITHDRAWING,
                            StoreRequestStatus.FINISHED,
                        )
                    ),
                    StoreRequest.answer_state.is_not(None),
                )
                .order_by(StoreRequest.id)
            )
        )
    moved = 0
    for record_id in found:
        try:
            with sessions.transaction() as db:
                moved += _follow(db, scope.tenant_id, record_id, run_context)
        except Exception:
            logger.exception("inventory: a heard answer could not be followed")
    outcome = sys.modules[type(run_context).__module__].JobOutcome
    return outcome(counters={"requests": moved})


def _follow(db: Any, tenant_id: UUID, record_id: UUID, run_context: Any) -> int:
    row = db.get(StoreRequest, record_id, with_for_update=True)
    if row is None or row.tenant_id != tenant_id:
        return 0
    step = step_for(row.status.value, row.answer_state)
    if step is None:
        return 0
    now = run_context.started_at
    ctx = ListContext(db, tenant_id, None, running_job() or "", now, audience=STAFF)
    key = Key("job", f"{step}:{record_id}:{now.isoformat()}")
    # each word written whole: the register reads which steps a job takes
    match step:
        case "finish":
            carry_out(ctx, StoreRequest, "finish", record_id, key=key)
        case "refuse":
            why = row.answer_reason or "As they answered."
            carry_out(ctx, StoreRequest, "refuse", record_id, key=key, reason=why)
        case "reopen":
            carry_out(ctx, StoreRequest, "reopen", record_id, key=key)
        case "withdrawn_there":
            carry_out(ctx, StoreRequest, "withdrawn_there", record_id, key=key)
        case "goes_on":
            carry_out(ctx, StoreRequest, "goes_on", record_id, key=key)
    return 1


__all__ = ["FOLLOW_RIGHT", "job", "step_for"]
