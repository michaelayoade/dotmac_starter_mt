"""The buttons of a tax return, each by the service's own function."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import date, datetime
from functools import partial
from typing import Any
from uuid import UUID

from dotmac_kernel.commands import DONE, Answer, Command, Key, Locked, run_command
from dotmac_kernel.display import company_day, load_display
from dotmac_kernel.exceptions import BadRequestError, ConflictError, NotFoundError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.money import Money, currency
from dotmac_kernel.record_actions import Act, Step, actions_of, carried_by
from dotmac_kernel.transactions import conflict_savepoint
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_tax import clearing, service
from dotmac_tax.forms import refused
from dotmac_tax.models import (
    StatutoryReport,
    StatutoryReportDefinition,
    StatutoryReportLine,
    StatutoryReportValue,
    TaxFilingObligation,
    TaxReturn,
    TaxReturnEvent,
    TaxReturnLine,
)


def _row(ctx: ListContext, record_id: UUID) -> Any:
    row = ctx.db.get(TaxReturn, record_id)
    if row is None or row.tenant_id != ctx.tenant_id:
        raise NotFoundError("There is no such return.")
    return row


def _said(values: Mapping[str, Any], name: str) -> str:
    found = str(values.get(name) or "").strip()
    if not found:
        raise BadRequestError("Say the reference.")
    return found


def _prepare(ctx: ListContext, row: Any, reason: str, values: Any) -> None:
    service.prepare_tax_return(
        ctx.db,
        tenant_id=ctx.tenant_id,
        return_id=row.id,
        prepared_by_id=UUID(ctx.actor_id),
        prepared_at=ctx.now,
    )


def _approve(ctx: ListContext, row: Any, reason: str, values: Any) -> None:
    service.approve_tax_return(
        ctx.db,
        tenant_id=ctx.tenant_id,
        return_id=row.id,
        approved_by_id=UUID(ctx.actor_id),
        approved_at=ctx.now,
    )


def _withdraw(ctx: ListContext, row: Any, reason: str, values: Any) -> None:
    service.withdraw_tax_approval(
        ctx.db,
        tenant_id=ctx.tenant_id,
        return_id=row.id,
        withdrawn_by_id=UUID(ctx.actor_id),
        withdrawn_at=ctx.now,
    )


def _back_to_draft(ctx: ListContext, row: Any, reason: str, values: Any) -> None:
    service.return_tax_return_to_draft(
        ctx.db,
        tenant_id=ctx.tenant_id,
        return_id=row.id,
        returned_by_id=UUID(ctx.actor_id),
        returned_at=ctx.now,
    )


def _filed_at(ctx: ListContext, row: Any, day: date | None) -> datetime:
    """The moment kept for the day it was handed to the authority; empty: now."""
    today = company_day(ctx.db, ctx.tenant_id, ctx.now)
    if day is None or day == today:
        return ctx.now
    if day > today:
        raise ConflictError(
            "The day it was filed is not later than today.", code="blocked"
        )
    period = ctx.db.get(TaxFilingObligation, row.obligation_id)
    if day < period.period_start:
        raise ConflictError("It was not filed before its period began.", code="blocked")
    zone = load_display(ctx.db, ctx.tenant_id).timezone
    filed = datetime.combine(day, ctx.now.astimezone(zone).time(), zone)
    first = (
        None
        if row.original_return_id is None
        else ctx.db.get(TaxReturn, row.original_return_id)
    )
    if first is not None and first.filed_at is not None and filed <= first.filed_at:
        raise ConflictError(
            "A correction is filed after the return it corrects.", code="blocked"
        )
    return filed


def _file(ctx: ListContext, row: Any, reason: str, values: Any) -> None:
    service.file_tax_return(
        ctx.db,
        tenant_id=ctx.tenant_id,
        return_id=row.id,
        filed_by_id=UUID(ctx.actor_id),
        filed_at=_filed_at(ctx, row, values.get("filed_on")),
        filing_reference=_said(values, "filing_reference"),
    )


def _book_filing(ctx: ListContext, record_id: UUID) -> None:
    clearing.book_at_filing(ctx.db, _row(ctx, record_id), actor=ctx.actor_id)


def _answer(function: Callable[..., Any]) -> Callable[..., None]:
    def work(ctx: ListContext, row: Any, reason: str, values: Any) -> None:
        function(
            ctx.db,
            tenant_id=ctx.tenant_id,
            return_id=row.id,
            recorded_by_id=UUID(ctx.actor_id),
            recorded_at=ctx.now,
            authority_reference=_said(values, "authority_reference"),
        )

    return work


def _reject(ctx: ListContext, row: Any, reason: str, values: Any) -> None:
    clearing.refuse_if_used_later(ctx.db, row)
    _answer(service.reject_tax_return)(ctx, row, reason, values)


def _unbook_filing(ctx: ListContext, record_id: UUID) -> None:
    clearing.reverse_at_rejection(
        ctx.db,
        _row(ctx, record_id),
        actor=ctx.actor_id,
        day=company_day(ctx.db, ctx.tenant_id, ctx.now),
    )


def _amend(ctx: ListContext, row: Any, reason: str, values: Any) -> None:
    said = values.get("adjustment_amount")
    money = currency(row.currency_code)
    service.amend_tax_return(
        ctx.db,
        tenant_id=ctx.tenant_id,
        original_return_id=row.id,
        adjustment=Money.of(said if said is not None else row.adjustment_amount, money),
        reason=reason,
        created_by_id=UUID(ctx.actor_id),
        created_at=ctx.now,
    )


def _period_of(db: Session, tenant_id: UUID, return_id: UUID) -> Any:
    found = db.scalar(
        select(TaxReturn.obligation_id).where(
            TaxReturn.tenant_id == tenant_id, TaxReturn.id == return_id
        )
    )
    return {TaxFilingObligation: [found]}


def _period_and_lines(db: Session, tenant_id: UUID, return_id: UUID) -> Any:
    lines = db.scalars(
        select(TaxReturnLine.id).where(
            TaxReturnLine.tenant_id == tenant_id,
            TaxReturnLine.return_id == return_id,
        )
    ).all()
    return {**_period_of(db, tenant_id, return_id), TaxReturnLine: lines}


_STEPS = {
    "prepare": Step(writes=(TaxReturnEvent,)),
    "approve": Step(writes=(TaxReturnEvent,)),
    "withdraw_approval": Step(writes=(TaxReturnEvent,)),
    "back_to_draft": Step(writes=(TaxReturnEvent,)),
    "file": Step(
        writes=(TaxFilingObligation, TaxReturnLine, TaxReturnEvent),
        also=_period_of,
        then=True,
    ),
    "accept": Step(writes=(TaxFilingObligation, TaxReturnEvent), also=_period_of),
    "reject": Step(
        writes=(TaxFilingObligation, TaxReturnLine, TaxReturnEvent),
        also=_period_and_lines,
        then=True,
    ),
    "amend": Step(
        writes=(
            StatutoryReport,
            StatutoryReportValue,
            StatutoryReportLine,
            TaxReturnEvent,
        )
    ),
}


def _inside(
    work: Callable[[ListContext, Any, str, Mapping[str, Any]], Any],
) -> Callable[..., Answer]:
    """The action's own command runs this as its rule: right, lock, from and
    to, once per press and the audit line are the command's."""

    def run(
        ctx: ListContext,
        record_id: UUID,
        *,
        key: Key,
        reason: str = "",
        day: date | None = None,
        values: Mapping[str, Any] | None = None,
    ) -> Answer:
        row = _row(ctx, record_id)
        refused(lambda: work(ctx, row, reason, values or {}))
        return Answer(DONE, row.id, ctx.actor_id, ctx.now, row.status)

    return run


def _booked_after(
    command: Command,
    work: Callable[[ListContext, Any, str, Mapping[str, Any]], Any],
    book: Callable[[ListContext, UUID], None],
) -> Callable[..., Answer]:
    """The status and tax's own rows first, then the ledger's entry in the same
    save: an entry it refuses undoes the status too."""

    def run(
        ctx: ListContext,
        record_id: UUID,
        *,
        key: Key,
        reason: str = "",
        day: date | None = None,
        values: Mapping[str, Any] | None = None,
    ) -> Answer:
        def rule(locked: Locked, value: Act, now: datetime) -> tuple[Any, ...]:
            row = _row(ctx, record_id)
            refused(lambda: work(ctx, row, value.reason, value.values))
            return ()

        with conflict_savepoint(ctx.db):
            return run_command(
                ctx,
                replace(command, rule=rule, loads=False),
                Act(record_id, reason, day, dict(values or {})),
                key,
                then=partial(book, ctx, record_id),
            )

    return run


def wire(module: ModuleManifest) -> None:
    actions_of(StatutoryReportDefinition, module=module)
    commands = actions_of(TaxReturn, module=module, steps=_STEPS)
    for code, work in (
        ("prepare", _prepare),
        ("approve", _approve),
        ("withdraw_approval", _withdraw),
        ("back_to_draft", _back_to_draft),
        ("accept", _answer(service.accept_tax_return)),
        ("amend", _amend),
    ):
        carried_by(TaxReturn, code, _inside(work), inside=True)
    for code, work, book in (
        ("file", _file, _book_filing),
        ("reject", _reject, _unbook_filing),
    ):
        carried_by(TaxReturn, code, _booked_after(commands[code], work, book))


__all__ = ["wire"]
