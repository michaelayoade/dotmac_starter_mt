"""Closing, reopening and locking a month asks another person, where the
company says so (``month_close_needs_approval``).

The asking is kept as an event of the month, with the number of its approval;
the approving is the link with Approvals (``approvals_link``). An approval is for
one asking: the books as they were, the month as it was last moved and the
reason given."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.commands import Locked
from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.fingerprints import fingerprint_of
from dotmac_kernel.setting_scopes import SettingScope
from dotmac_kernel.settings_resolver import resolve_strict
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_accounting import month_end, service
from dotmac_accounting.models import FiscalPeriod, PeriodEvent, PostedLedgerLine
from dotmac_accounting.posting_settings import (
    APPROVALS_NEEDED,
    MONTH_APPROVALS_POINT,
    MONTH_CLOSE_APPROVAL,
)

#: What is asked, and the statuses it is asked of.
ACTS: Final = {
    "close": ("OPEN", "REOPENED"),
    "reopen": ("SOFT_CLOSED",),
    "lock": ("SOFT_CLOSED",),
}


def _road() -> Any | None:
    try:
        found: Any = active_contributions(MONTH_APPROVALS_POINT)
    except ContributionError:  # nothing is composed
        return None
    return found[0].target if found else None


def required(db: Session, tenant_id: UUID) -> bool:
    scope = SettingScope.tenant(tenant_id)
    return bool(resolve_strict(db, MONTH_CLOSE_APPROVAL, scope=scope))


def _needed_road() -> Any:
    road = _road()
    if road is None:
        raise ConflictError(APPROVALS_NEEDED, code="blocked")
    return road


#: The events that move a month.
_MOVES: Final = ("open", "soft_close", "reopen", "lock")


def digest(db: Session, period: FiscalPeriod, act: str, reason: str) -> str:
    """The month as it is asked about: its status, when it was last moved, its
    lines, what stands open and why it is asked. A change of any of them ends
    what was approved."""
    event = PeriodEvent
    moved = db.scalar(
        select(event.id)
        .where(
            event.tenant_id == period.tenant_id,
            event.period_id == period.id,
            event.event_kind.in_(_MOVES),
        )
        .order_by(event.occurred_at.desc(), event.id.desc())
        .limit(1)
    )
    line = PostedLedgerLine
    lines, last = db.execute(
        select(func.count(line.id), func.max(line.posted_at)).where(
            line.tenant_id == period.tenant_id,
            line.posting_date.between(period.start_date, period.end_date),
        )
    ).one()
    return fingerprint_of(
        {
            "act": act,
            "month": str(period.id),
            "status": str(getattr(period.status, "value", period.status)),
            "reopening": str(period.reopen_token or ""),
            "moved": str(moved or ""),
            "reason": reason,
            "lines": int(lines),
            "last": "" if last is None else last.isoformat(),
            "open": month_end.open_marks(db, period),
        }
    )


def asked(db: Session, tenant_id: UUID, period_id: UUID, act: str) -> list[PeriodEvent]:
    """The askings of this act of the month, newest first."""
    event = PeriodEvent
    return list(
        db.scalars(
            select(event)
            .where(
                event.tenant_id == tenant_id,
                event.period_id == period_id,
                event.event_kind == f"ask_{act}",
            )
            .order_by(event.occurred_at.desc())
        )
    )


def ask(
    db: Session,
    locked: Locked,
    period: FiscalPeriod,
    act: str,
    reason: str,
    now: datetime,
) -> None:
    if not required(db, locked.tenant_id):
        raise ConflictError("Nobody has to approve this.", code="blocked")
    before = asked(db, locked.tenant_id, period.id, act)
    reason = _kept_words(reason)
    run_id = _needed_road().ask(
        db,
        locked.tenant_id,
        period.id,
        act,
        digest(db, period, act, reason),
        title=f"{act.capitalize()} {period.name}",
        actor_id=UUID(str(locked.actor_id)),
        earlier=[UUID(str(row.approval_reference)) for row in before],
    )
    service.note_asked(
        db,
        scope=TenantScope(locked.tenant_id),
        period_id=period.id,
        act=act,
        approval_reference=str(run_id),
        reason=reason,
        actor_ref=locked.actor_id,
        occurred_at=now,
    )


def clear(db: Session, locked: Locked, period: FiscalPeriod, act: str) -> str | None:
    """What the month's event keeps of the approval, used here once; ``None``
    where the company asks none. Refused without one by somebody else."""
    if not required(db, locked.tenant_id):
        return None
    road = _needed_road()
    before = asked(db, locked.tenant_id, period.id, act)
    if not before:
        raise ConflictError("Ask for approval first.", code="blocked")
    return str(
        road.cleared(
            db,
            locked.tenant_id,
            period.id,
            act,
            digest(db, period, act, reason_of(before[0])),
            run_id=UUID(str(before[0].approval_reference)),
            actor_id=UUID(str(locked.actor_id)),
        )
    )


def _kept_words(reason: str) -> str:
    return reason.strip()[:2000]


def reason_of(asking: PeriodEvent) -> str:
    return str(asking.evidence.get("reason", ""))


def form_reason(db: Session, tenant_id: UUID, period_id: UUID, act: str) -> str | None:
    """What the press's form opens with: the reason this act was asked with."""
    if not required(db, tenant_id):
        return None
    before = asked(db, tenant_id, period_id, act)
    return (reason_of(before[0]) or None) if before else None


def reason_for(
    db: Session, tenant_id: UUID, period_id: UUID, act: str, typed: str
) -> str:
    """The reason the act goes ahead with: the one it was asked with. Another
    one typed at the press is another asking, and refused."""
    before = asked(db, tenant_id, period_id, act)
    if not before:
        raise ConflictError("Ask for approval first.", code="blocked")
    said = reason_of(before[0])
    if typed and _kept_words(typed) != said:
        raise ConflictError(
            "It was asked with another reason: press with that one, or ask again.",
            code="blocked",
        )
    return said


__all__ = [
    "ACTS",
    "ask",
    "asked",
    "clear",
    "digest",
    "form_reason",
    "reason_for",
    "reason_of",
    "required",
]
