"""What the months were asked to check, remembered beyond the module that asked.

A check belongs to the module that answers it. Where the program no longer has
that module there is nobody to ask: the month then says "not checked" and never
"in order", and a check set to stop the close still stops it, until a person who
may close stops asking, with a reason.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import datetime
from typing import Any, Final
from uuid import UUID, uuid4

from dotmac_kernel import standing as kernel
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.models import Party
from dotmac_kernel.module_choice import left_behind
from dotmac_kernel.setting_scopes import SettingScope
from dotmac_kernel.settings_models import DomainSettingHistory
from dotmac_kernel.settings_resolver import resolve_strict
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_accounting.models import (
    FiscalPeriod,
    MonthCheckAsked,
    PeriodStatus,
)

_LOG: Final = logging.getLogger(__name__)


def _set_by(db: Session, tenant_id: UUID, spec: Any) -> str:
    """Who last saved the level; the module where nobody changed it."""
    who = db.scalar(
        select(DomainSettingHistory.changed_by_party_id)
        .where(
            DomainSettingHistory.tenant_id == tenant_id,
            DomainSettingHistory.domain == str(spec.domain),
            DomainSettingHistory.key == spec.key,
        )
        .order_by(DomainSettingHistory.changed_at.desc())
        .limit(1)
    )
    person = None if who is None else db.get(Party, who)
    return str(spec.domain) if person is None else person.display_name[:200]


def remember(
    db: Session,
    tenant_id: UUID,
    sources: list[Any],
    now: datetime,
    *,
    only_new: bool = False,
) -> None:
    """Writes down, or brings up to date, what each present source asks. A
    module that is back answers for itself again."""
    for source in sources:
        spec = getattr(source, "level", None)
        code = getattr(source, "code", None)
        if spec is None or code is None:
            continue
        try:
            with db.begin_nested():
                level = str(
                    resolve_strict(db, spec, scope=SettingScope.tenant(tenant_id))
                )
                row = db.scalar(
                    select(MonthCheckAsked).where(
                        MonthCheckAsked.tenant_id == tenant_id,
                        MonthCheckAsked.code == code,
                    )
                )
                if row is None:
                    if level == kernel.NOTHING:
                        continue
                    row = MonthCheckAsked(
                        id=uuid4(),
                        tenant_id=tenant_id,
                        code=code,
                        asked_at=now,
                    )
                    db.add(row)
                elif only_new:
                    # inside the close command a row it didn't lock can't
                    # change: the hourly job brings it up to date
                    continue
                row.label = str(source.label)[:120]
                row.level = level
                row.asked_by = str(spec.domain)[:80]
                row.set_by = _set_by(db, tenant_id, spec)
                row.stopped_at = row.stopped_by = row.stop_reason = None
                db.flush()
        except Exception:  # a check that can't be read stops the close by itself
            _LOG.exception("month end: %s could not be remembered", code)


def absent(db: Session, tenant_id: UUID, present: set[str]) -> list[MonthCheckAsked]:
    """What was asked and nobody here answers for."""
    rows = db.scalars(
        select(MonthCheckAsked)
        .where(
            MonthCheckAsked.tenant_id == tenant_id,
            MonthCheckAsked.level != kernel.NOTHING,
        )
        .order_by(MonthCheckAsked.code)
    )
    return [row for row in rows if row.code not in present]


def not_checked(row: MonthCheckAsked) -> str:
    return f"{row.asked_by} not checked: {row.label}"


def months_asking(db: Any, tenant_id: UUID, schemas: frozenset[str]) -> list[str]:
    """Said before a module is switched off: the months that ask it for a check.
    It only tells; nothing here stops the removal."""
    asked = [
        row
        for row in absent(db, tenant_id, set())
        if row.stopped_at is None and f"mod_{row.asked_by.replace('_', '')}" in schemas
    ]
    if not asked:
        return []
    months = db.scalars(
        select(FiscalPeriod.name)
        .where(
            FiscalPeriod.tenant_id == tenant_id,
            FiscalPeriod.status.in_((PeriodStatus.OPEN, PeriodStatus.REOPENED)),
        )
        .order_by(FiscalPeriod.start_date)
    ).all()
    named = ", ".join(months) or "no month is open now"
    return [
        f"Months ask it for a check ({row.level}): {row.label}: {named}"
        for row in asked
    ]


left_behind(months_asking)


def options(ctx: Any) -> list[tuple[str, LocalizedText]]:
    from dotmac_accounting.month_end import present_codes

    return [
        (row.code, LocalizedText("accounting.asked_check", not_checked(row)))
        for row in absent(ctx.db, ctx.tenant_id, present_codes())
        if row.stopped_at is None
    ]


def stop_asking(ctx: Any, record_id: str, values: Mapping[str, Any]) -> None:
    """Only for a check nobody here answers for: one whose module is here is
    ended by its own setting."""
    from dotmac_accounting.month_end import present_codes

    why = str(values.get("why") or "").strip()
    if not why:
        raise ConflictError("Say why.", code="blocked")
    rows = absent(ctx.db, ctx.tenant_id, present_codes())
    row = next(
        (r for r in rows if r.code == values.get("check") and r.stopped_at is None),
        None,
    )
    if row is None:
        raise ConflictError("Choose a check nobody answers for.", code="blocked")
    row.stopped_at, row.stopped_by, row.stop_reason = ctx.now, ctx.actor_id, why[:400]
    ctx.db.flush()
    write_audit_event(
        ctx.db,
        tenant_id=ctx.tenant_id,
        actor_type="user",
        actor_id=ctx.actor_id,
        action="accounting.month_check.stopped",
        entity_type="month_check_asked",
        entity_id=str(row.id),
        details={"code": row.code, "why": why[:400]},
    )


__all__ = ["absent", "not_checked", "options", "remember", "stop_asking"]
