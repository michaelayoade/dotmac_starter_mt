"""Our kinds of complaint under the regulator's categories, by the day a
mapping takes over (J64).

A version a filed return used is never changed: no row is added, and none
changed, from a day on or before a period already filed."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.audit_record import write_fields
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ListContext
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_compliance_reporting.models import (
    DutyPeriod,
    RegulatorCategory,
    ReportingObligation,
    SentFile,
    SentStatus,
)

#: The data object a duty's file of these figures is made over.
DATA_CODE: Final = "compliance_reporting.regulator_figures"
NOT_MAPPED: Final = "not mapped"
_FILED: Final = (
    "A return was already filed for a period this would apply to. Add the "
    "change from a later day."
)
_TWICE: Final = "That kind already has a category from that day."


def _said(name: str) -> str:
    return " ".join(name.split()).casefold()


def in_force(db: Session, tenant_id: UUID, day: date) -> dict[str, str]:
    """Our kind (as compared) to the regulator's category, as of ``day``."""
    found: dict[str, str] = {}
    for row in db.scalars(
        select(RegulatorCategory)
        .where(
            RegulatorCategory.tenant_id == tenant_id,
            RegulatorCategory.from_day <= day,
        )
        .order_by(RegulatorCategory.from_day)
    ):
        found[_said(row.ours)] = row.theirs
    return found


def filed_as(
    categories: Mapping[str, str], parts: Sequence[Any], operation: str
) -> list[tuple[str, object, tuple[str, ...]]]:
    """``(category, figure, kinds with no category)``: counts added up, an
    average weighted by its lines. Nothing is left out."""
    held: dict[str, list[Any]] = {}
    for part in parts:
        theirs = categories.get(_said(part.value), NOT_MAPPED)
        held.setdefault(theirs, []).append(part)
    out: list[tuple[str, object, tuple[str, ...]]] = []
    for theirs in sorted(held, key=lambda name: (name == NOT_MAPPED, name)):
        group = held[theirs]
        counted = [part for part in group if part.figure is not None]
        figure: object = None
        if operation == "average":
            lines = sum(part.number for part in counted)
            if lines:
                figure = (
                    sum(part.figure * part.number for part in counted) / lines
                ).quantize(Decimal("0.01"), ROUND_HALF_UP)
        else:
            figure = sum((part.figure for part in counted), Decimal(0))
        unmapped = (
            tuple(sorted(part.value or "not said" for part in group))
            if theirs == NOT_MAPPED
            else ()
        )
        out.append((theirs, figure, unmapped))
    return out


def _filed_from(db: Session, tenant_id: UUID, day: date) -> bool:
    """Whether a period starting on or after ``day`` was filed with these
    figures: ticked done, or its file sent."""
    sent = (
        select(SentFile.id)
        .where(
            SentFile.tenant_id == tenant_id,
            SentFile.period_id == DutyPeriod.id,
            SentFile.status == SentStatus.SENT,
        )
        .exists()
    )
    return (
        db.scalar(
            select(DutyPeriod.id)
            .join(
                ReportingObligation,
                (ReportingObligation.tenant_id == DutyPeriod.tenant_id)
                & (ReportingObligation.id == DutyPeriod.obligation_id),
            )
            .where(
                DutyPeriod.tenant_id == tenant_id,
                DutyPeriod.period_start >= day,
                ReportingObligation.file_data == DATA_CODE,
                (DutyPeriod.status == "done") | sent,
            )
            .limit(1)
        )
        is not None
    )


def _as_day(value: object) -> date:
    return value if isinstance(value, date) else date.fromisoformat(str(value))


def _refuse(
    db: Session,
    tenant_id: UUID,
    from_day: date,
    ours: str,
    but: UUID | None = None,
) -> None:
    if _filed_from(db, tenant_id, from_day):
        raise ConflictError(_FILED)
    for row in db.scalars(
        select(RegulatorCategory).where(
            RegulatorCategory.tenant_id == tenant_id,
            RegulatorCategory.from_day == from_day,
        )
    ):
        if row.id != but and _said(row.ours) == _said(ours):
            raise ConflictError(_TWICE)


def add(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    _refuse(ctx.db, ctx.tenant_id, _as_day(values["from_day"]), values["ours"])
    ctx.db.add(RegulatorCategory(id=record_id, tenant_id=ctx.tenant_id, **values))
    ctx.db.flush()


def change(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    row: Any = ctx.db.get(RegulatorCategory, record_id, with_for_update=True)
    if _filed_from(ctx.db, ctx.tenant_id, row.from_day):
        raise ConflictError(_FILED)
    _refuse(
        ctx.db,
        ctx.tenant_id,
        _as_day(values.get("from_day", row.from_day)),
        values.get("ours", row.ours),
        but=row.id,
    )
    write_fields(RegulatorCategory, row, values)
    ctx.db.flush()
