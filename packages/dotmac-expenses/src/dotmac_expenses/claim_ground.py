"""The ground on which a job moves one claim for another application, holding no
right of expenses: handing in the claim made from what was received, giving it
back to be handed in again when its receipts arrive later, or taking back an
approval finance refused. Only the job that is doing it says so."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.contributions import CommandGround
from dotmac_kernel.exceptions import ForbiddenError
from sqlalchemy import select

from dotmac_expenses.models import ExpenseClaim

GROUND: Final = "expenses.claim_received"
_acting: ContextVar[UUID | None] = ContextVar("expense_claim_acting", default=None)


def said(claim_id: UUID) -> str:
    return f"{GROUND}:{claim_id}"


@contextmanager
def acting_for(claim_id: UUID) -> Iterator[None]:
    token = _acting.set(claim_id)
    try:
        yield
    finally:
        _acting.reset(token)


def acting(claim_id: UUID) -> bool:
    """Whether the job is doing that claim now."""
    return _acting.get() == claim_id


def _covers(
    db: Any,
    *,
    tenant_id: UUID,
    run_id: UUID,
    command: str,
    subject_id: str,
    content_digest: str,
    refused: str,
    acted_by: UUID | None,
    act_key: str,
) -> None:
    """Only this claim, only while the job does it: no page or request can."""
    if (
        _acting.get() != run_id
        or subject_id != str(run_id)
        or content_digest != said(run_id)
        or refused
        or acted_by is not None
    ):
        raise ForbiddenError("You do not have the right to do this.")


def _hold(db: Any, tenant_id: UUID, run_id: UUID) -> object:
    return db.scalar(
        select(ExpenseClaim.id)
        .where(ExpenseClaim.tenant_id == tenant_id, ExpenseClaim.id == run_id)
        .with_for_update()
    )


CLAIM_GROUND: Final = CommandGround(GROUND, _covers, _hold)

__all__ = ["CLAIM_GROUND", "GROUND", "acting", "acting_for", "said"]
