"""Return layouts and their boxes on the page, and the return of a period."""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal
from typing import Any
from uuid import UUID

from dotmac_kernel.display import company_day
from dotmac_kernel.exceptions import ConflictError, NotFoundError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.money import Money, currency
from sqlalchemy import func, select

from dotmac_tax import service
from dotmac_tax.forms import refused
from dotmac_tax.models import (
    StatutoryReportBox,
    StatutoryReportDefinition,
    TaxCode,
    TaxFilingObligation,
    TaxJurisdiction,
    TaxReturn,
)


def _refuse(why: str) -> ConflictError:
    return ConflictError(why, code="blocked")


def _mine(ctx: ListContext, model: Any, record_id: Any, what: str) -> Any:
    row = ctx.db.get(model, record_id, with_for_update=True)
    if row is None or row.tenant_id != ctx.tenant_id:
        raise NotFoundError(f"There is no such {what}.")
    return row


def _said(values: Mapping[str, Any], name: str, before: Any = "") -> str:
    found = str(values.get(name, before) or "").strip()
    return found


def _days(value: Any) -> int | None:
    if value is None:
        return None
    days = int(value)
    if not 0 <= days <= 365:
        raise _refuse("Days to pay are between 0 and 365.")
    return days


def create_layout(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    place = _mine(ctx, TaxJurisdiction, values["jurisdiction_id"], "jurisdiction")
    code, name = _said(values, "code"), _said(values, "name")
    payable = _said(values, "payable_box_code")
    if not code or not name or not payable:
        raise _refuse("Give a code, a name and the box that is paid.")
    taken = ctx.db.scalar(
        select(StatutoryReportDefinition.id).where(
            StatutoryReportDefinition.tenant_id == ctx.tenant_id,
            StatutoryReportDefinition.jurisdiction_id == place.id,
            StatutoryReportDefinition.code == code,
        )
    )
    if taken is not None:
        raise _refuse("This code is already used for the jurisdiction.")
    ctx.db.add(
        StatutoryReportDefinition(
            id=record_id,
            tenant_id=ctx.tenant_id,
            jurisdiction_id=place.id,
            code=code,
            name=name,
            currency_code=place.currency_code,
            minor_units=place.minor_units,
            payable_box_code=payable,
            filing_every=values.get("filing_every") or None,
            due_after_days=_days(values.get("due_after_days")),
            taxpayer_ref=_said(values, "taxpayer_ref"),
            periods_from=values.get("periods_from"),
            status="active",
        )
    )
    ctx.db.flush()
    return record_id


def change_layout(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    row = _mine(ctx, StatutoryReportDefinition, record_id, "return layout")
    for fixed in ("jurisdiction_id", "code"):
        if fixed in values and values[fixed] != getattr(row, fixed):
            raise _refuse("This can't be changed once made.")
    for name in ("name", "payable_box_code"):
        said = _said(values, name, getattr(row, name))
        if not said:
            raise _refuse("Give a name and the box that is paid.")
        setattr(row, name, said)
    row.taxpayer_ref = _said(values, "taxpayer_ref", row.taxpayer_ref)
    row.filing_every = values.get("filing_every", row.filing_every) or None
    row.due_after_days = _days(values.get("due_after_days", row.due_after_days))
    row.periods_from = values.get("periods_from", row.periods_from)
    ctx.db.flush()


def _boxes(said: Any) -> list[str]:
    """Box codes as typed: parted by commas or spaces."""
    return str(said or "").replace(",", " ").split()


def _box(
    ctx: ListContext, layout: Any, values: Mapping[str, Any], own: UUID | None
) -> dict[str, Any]:
    adds = _boxes(values.get("adds"))
    takes_off = _boxes(values.get("takes_off"))
    tax_id = values.get("tax_code_id")
    side = values.get("side") or None
    if adds or takes_off:
        if tax_id or side:
            raise _refuse("A box worked out from others takes no tax of its own.")
    else:
        tax = _mine(ctx, TaxCode, tax_id, "tax")
        if tax.jurisdiction_id != layout.jurisdiction_id:
            raise _refuse("The tax belongs to another jurisdiction.")
        tax_id = tax.id
    code, label = _said(values, "box_code"), _said(values, "label")
    if not code or not label:
        raise _refuse("Give the box a code and what it says.")
    found = ctx.db.scalar(
        select(StatutoryReportBox.id).where(
            StatutoryReportBox.tenant_id == ctx.tenant_id,
            StatutoryReportBox.definition_id == layout.id,
            StatutoryReportBox.box_code == code,
        )
    )
    if found is not None and found != own:
        raise _refuse("This box is already in the layout.")
    if adds or takes_off:
        # only boxes above this one, so that no box can stand on itself
        wanted = [
            StatutoryReportBox.tenant_id == ctx.tenant_id,
            StatutoryReportBox.definition_id == layout.id,
        ]
        if own is not None:
            mine = _mine(ctx, StatutoryReportBox, own, "box")
            wanted.append(StatutoryReportBox.sequence < mine.sequence)
        above = set(ctx.db.scalars(select(StatutoryReportBox.box_code).where(*wanted)))
        if missing := [name for name in (*adds, *takes_off) if name not in above]:
            raise _refuse(f"No box {missing[0]} above this one.")
    times = values.get("multiplier")
    return {
        "box_code": code,
        "label": label,
        "tax_code_id": tax_id or None,
        "side": side,
        "adds": " ".join(adds) or None,
        "takes_off": " ".join(takes_off) or None,
        "value_source": values.get("value_source") or "tax_amount",
        "multiplier": Decimal(1) if times is None else times,
    }


def create_box(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    layout = _mine(
        ctx, StatutoryReportDefinition, values["definition_id"], "return layout"
    )
    said = _box(ctx, layout, values, None)
    last = ctx.db.scalar(
        select(func.max(StatutoryReportBox.sequence)).where(
            StatutoryReportBox.tenant_id == ctx.tenant_id,
            StatutoryReportBox.definition_id == layout.id,
        )
    )
    ctx.db.add(
        StatutoryReportBox(
            id=record_id,
            tenant_id=ctx.tenant_id,
            definition_id=layout.id,
            sequence=(last or 0) + 1,
            **said,
        )
    )
    ctx.db.flush()
    return record_id


def change_box(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    row = _mine(ctx, StatutoryReportBox, record_id, "box")
    layout = _mine(ctx, StatutoryReportDefinition, row.definition_id, "return layout")
    kept = (
        "box_code",
        "label",
        "tax_code_id",
        "side",
        "adds",
        "takes_off",
        "value_source",
        "multiplier",
    )
    said = {name: values.get(name, getattr(row, name)) for name in kept}
    for name, value in _box(ctx, layout, said, row.id).items():
        setattr(row, name, value)
    ctx.db.flush()


def correct_return(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    """A new version of a filed return, with why. The first stays as filed."""
    row = _mine(ctx, TaxReturn, record_id, "return")
    refused(
        lambda: service.correct_tax_return(
            ctx.db,
            tenant_id=ctx.tenant_id,
            original_return_id=row.id,
            reason=str(values.get("why") or ""),
            created_by_id=UUID(ctx.actor_id),
            created_at=ctx.now,
        )
    )


def make_return(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """The period's figures from the register as a draft return; a draft made
    before is brought up to date."""
    period = _mine(ctx, TaxFilingObligation, record_id, "period")
    # a correction of a filed return is a draft of a period that is filed
    correction = ctx.db.scalar(
        select(TaxReturn)
        .where(
            TaxReturn.tenant_id == ctx.tenant_id,
            TaxReturn.obligation_id == period.id,
            TaxReturn.status == "draft",
            TaxReturn.original_return_id.is_not(None),
        )
        .with_for_update()
    )
    if period.status != "open" and correction is None:
        raise _refuse("This period is already filed.")
    if company_day(ctx.db, ctx.tenant_id, ctx.now) <= period.period_end:
        raise _refuse("The period has not ended.")
    under_way = correction or ctx.db.scalar(
        select(TaxReturn)
        .where(
            TaxReturn.tenant_id == ctx.tenant_id,
            TaxReturn.obligation_id == period.id,
            TaxReturn.status != "superseded",
        )
        .with_for_update()
    )
    if under_way is not None and under_way.status != "draft":
        raise _refuse("A return of this period is already under way.")
    actor = UUID(ctx.actor_id)

    def make() -> None:
        report = service.generate_statutory_report(
            ctx.db,
            tenant_id=ctx.tenant_id,
            obligation_id=period.id,
            generated_by_id=actor,
            generated_at=ctx.now,
        )
        if under_way is None:
            service.create_tax_return(
                ctx.db,
                tenant_id=ctx.tenant_id,
                report_id=report.id,
                adjustment=Money.of(0, currency(report.currency_code)),
                created_by_id=actor,
                created_at=ctx.now,
            )
            return
        under_way.report_id = report.id
        under_way.report_amount = report.total_payable
        under_way.payable_amount = report.total_payable + under_way.adjustment_amount
        ctx.db.flush()

    refused(make)


__all__ = [
    "change_box",
    "change_layout",
    "correct_return",
    "create_box",
    "create_layout",
    "make_return",
]
