"""The reports of a closed month, kept as files on it, and who signed for them.

A file of a closed month is never taken off: a wrong one is said to be replaced
by another, with why, and both stay. Signing keeps who signed, when and which
files stood then; signing again adds another signature."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from functools import partial
from typing import Any, Final
from uuid import UUID, uuid4

from dotmac_kernel.display import company_day
from dotmac_kernel.doctype_resource import KeptFiles
from dotmac_kernel.exceptions import ConflictError, NotFoundError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.models import Party
from dotmac_kernel.record_files import record_files_road
from dotmac_kernel.records import Entry
from sqlalchemy import func, select

from dotmac_accounting.models import (
    FiscalPeriod,
    MonthFileReplacement,
    MonthSignature,
    PostedLedgerLine,
)
from dotmac_accounting.reports import _closing_journals

CLOSED: Final = ("SOFT_CLOSED", "LOCKED")
RECORD: Final = "accounting.fiscal_period"


def _name(ctx: ListContext, person_id: UUID) -> str:
    person = ctx.db.get(Party, person_id)
    return "" if person is None else person.display_name


def replaced(
    ctx: ListContext, period_id: UUID, file_id: UUID, by_file_id: UUID, why: str
) -> None:
    ctx.db.add(
        MonthFileReplacement(
            id=uuid4(),
            tenant_id=ctx.tenant_id,
            period_id=period_id,
            file_id=file_id,
            by_file_id=by_file_id,
            reason=why[:500],
            replaced_by_id=UUID(ctx.actor_id),
            replaced_at=ctx.now,
        )
    )
    ctx.db.flush()


def notes(ctx: ListContext, period_id: UUID) -> Mapping[UUID, str]:
    rows = ctx.db.scalars(
        select(MonthFileReplacement).where(
            MonthFileReplacement.tenant_id == ctx.tenant_id,
            MonthFileReplacement.period_id == period_id,
        )
    )
    said = partial(company_day, ctx.db, ctx.tenant_id)
    return {
        row.file_id: f"Replaced on {said(row.replaced_at):%Y-%m-%d} by "
        f"{_name(ctx, row.replaced_by_id)}: {row.reason}"
        for row in rows
    }


KEPT_REPORTS: Final = KeptFiles(CLOSED, replaced, notes)


def sign(ctx: ListContext, record_id: str, values: Mapping[str, Any]) -> None:
    period = ctx.db.scalar(
        select(FiscalPeriod)
        .where(
            FiscalPeriod.tenant_id == ctx.tenant_id,
            FiscalPeriod.id == UUID(str(record_id)),
        )
        .with_for_update()
    )
    if period is None:
        raise NotFoundError("The month is not there.")
    if str(getattr(period.status, "value", period.status)) not in CLOSED:
        raise ConflictError("Close the month first.", code="blocked")
    road = record_files_road()
    held = (
        []
        if road is None or road.staff_named is None
        else list(road.staff_named(ctx, RECORD, period.id))
    )
    gone = notes(ctx, period.id)
    standing = [(str(one), name) for one, name, _ in held if one not in gone]
    if not standing:
        raise ConflictError(
            "Put the month's reports on it as files first.", code="blocked"
        )
    ctx.db.add(
        MonthSignature(
            id=uuid4(),
            tenant_id=ctx.tenant_id,
            period_id=period.id,
            signed_by_id=UUID(ctx.actor_id),
            signed_at=ctx.now,
            files=[{"id": one, "name": name} for one, name in standing],
        )
    )
    ctx.db.flush()


def _words(row: Any, changed: datetime | None) -> str:
    """A signature signs nothing once something was posted, up to the month's
    end, after it: in this month or an earlier one."""
    said = ", ".join(one["name"] for one in row.files)
    if changed is not None and row.signed_at < changed:
        return f"Signed before the books changed, no longer counts: {said}"
    return f"Signed: {said}"


def section(ctx: Any, record_id: str, *, limit: int, offset: int) -> list[Entry]:
    end = (
        select(FiscalPeriod.end_date)
        .where(
            FiscalPeriod.tenant_id == ctx.tenant_id,
            FiscalPeriod.id == UUID(str(record_id)),
        )
        .scalar_subquery()
    )
    changed = ctx.db.scalar(
        select(func.max(PostedLedgerLine.posted_at)).where(
            PostedLedgerLine.tenant_id == ctx.tenant_id,
            PostedLedgerLine.posting_date <= end,
            # the year's closing only moves what is already in the books
            PostedLedgerLine.journal_id.not_in(_closing_journals(ctx.tenant_id)),
        )
    )
    rows = ctx.db.scalars(
        select(MonthSignature)
        .where(
            MonthSignature.tenant_id == ctx.tenant_id,
            MonthSignature.period_id == UUID(str(record_id)),
        )
        .order_by(MonthSignature.signed_at.desc())
        .limit(limit)
        .offset(offset)
    )
    return [
        Entry(
            str(row.id),
            row.signed_at,
            _name(ctx, row.signed_by_id),
            _words(row, changed),
        )
        for row in rows
    ]


__all__ = ["CLOSED", "KEPT_REPORTS", "RECORD", "section", "sign"]
