"""Whether charging is on for a company: what would act on a missed payment
asks this first. Only evidence says yes; anything else is no."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final
from uuid import UUID

from dotmac_kernel.display import company_day
from sqlalchemy.orm import Session

from dotmac_subscriptions.money import charging_from

#: A run older than this says nothing about now.
_FRESH: Final = timedelta(days=2)


@dataclass(frozen=True, slots=True)
class _Code:
    code: str


@dataclass(frozen=True, slots=True)
class _Job:
    module_code: str
    spec: _Code


#: The run that asks for charges, and the one that takes in what pays them.
_RUNS: Final = (
    _Job("subscriptions", _Code("charge_run")),
    _Job("money_flows", _Code("waiting_charges")),
)


def charging_on(db: Session, tenant_id: UUID, now: datetime) -> bool:
    """Charging is switched on, and both runs ended well lately. A run that was
    skipped, failed or is switched off says no."""
    from dotmac_durable_timers import OUTCOME_OK, get_state

    from_day = charging_from(db, tenant_id)
    if from_day is None or from_day > company_day(db, tenant_id, now):
        return False
    for job in _RUNS:
        state = get_state(db, tenant_id, job, again=True)
        if (
            state is None
            or state.paused
            or state.last_run_at is None
            or state.last_outcome != OUTCOME_OK
        ):
            return False
        ran = state.last_run_at
        if ran.tzinfo is None:
            ran = ran.replace(tzinfo=now.tzinfo)
        if now - ran > _FRESH:
            return False
    return True


__all__ = ["charging_on"]
