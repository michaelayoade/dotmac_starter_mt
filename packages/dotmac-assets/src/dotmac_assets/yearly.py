"""What a kind of book written off by the year asks of its records, and whether
its figures have been confirmed. The arithmetic is in ``writeoff``."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.display import company_day
from dotmac_kernel.exceptions import BadRequestError
from dotmac_kernel.lists import ActionField, ActionRefused, ListContext
from dotmac_kernel.record_kind import action as record_action
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_assets.models import BookKind, BookTerm
from dotmac_assets.writeoff import Period, YearlyOf, YearRule


def _word(code: str, english: str) -> LocalizedText:
    return LocalizedText(f"assets.confirm_figures.{code}", english)


NOT_YEARLY: Final = _word("not_yearly", "Only a kind written off by the year")
TO_COME: Final = _word("to_come", "That day is still to come")
NO_NAME: Final = _word("no_name", "Say who confirmed")
WORDS: Final = (NOT_YEARLY, TO_COME, NO_NAME)


def rule_of(term: Any, kind: Any) -> YearRule:
    return YearRule(
        first_percent=term.first_percent or Decimal(0),
        yearly_percent=term.yearly_percent or Decimal(0),
        yearly_of=YearlyOf(term.yearly_of),
        yearly_in_first_year=term.first_year_yearly,
        first_year_by_months=term.first_year_by_months,
        disposal_year_counts=term.disposal_year,
        year_start_month=kind.year_start_month or 1,
    )


def stays_for(term: Any, currency: str) -> Decimal:
    """The sum that stays, refused where it is said in another currency."""
    if not term.stays_amount:
        return Decimal(0)
    if term.stays_currency != currency:
        raise BadRequestError(
            "The sum that stays is in another currency than the asset."
        )
    return term.stays_amount


def confirmed(db: Session, kind: Any) -> bool:
    """Somebody confirmed the figures, and no term was saved since that moment.
    Only a kind written off by the year asks it."""
    if kind.confirmed_at is None:
        return False
    return not any(
        changed > kind.confirmed_at
        for changed in db.scalars(
            select(BookTerm.updated_at).where(
                BookTerm.tenant_id == kind.tenant_id,
                BookTerm.book_kind_id == kind.id,
            )
        )
    )


def _confirm(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    kind = _now(ctx, BookKind, record_id)
    if kind is None or kind.period != Period.YEAR:
        raise ActionRefused(NOT_YEARLY)
    said = values["on_day"]
    day = said if isinstance(said, date) else date.fromisoformat(str(said))
    if day > company_day(ctx.db, ctx.tenant_id, ctx.now):
        raise ActionRefused(TO_COME)
    by = str(values["who"]).strip()[:200]
    if not by:
        raise ActionRefused(NO_NAME)
    kind.confirmed_by, kind.confirmed_on, kind.confirmed_at = by, day, ctx.now
    ctx.db.flush()


CONFIRM_FIGURES: Final = record_action(
    "confirm_figures",
    LocalizedText("assets.book_kind.confirm_figures", "Confirm the figures"),
    "assets.book_kind.change",
    _confirm,
    ask=(
        ActionField("who", _word("by", "Who confirmed"), required=True, max_length=200),
        ActionField("on_day", _word("on", "Confirmed on"), "date", required=True),
    ),
    refusals=WORDS,
)


def _now(ctx: ListContext, model: Any, record_id: Any) -> Any:
    return ctx.db.scalar(
        select(model).where(model.tenant_id == ctx.tenant_id, model.id == record_id)
    )


def check_kind(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """How often it is written off and when its year starts stay as saved:
    books copy them and runs are filed by them."""
    held = _now(ctx, BookKind, record_id)
    if held is None:
        return
    if "period" in values and Period(str(values["period"])) != Period(held.period):
        raise BadRequestError("How often a kind is written off does not change.")
    if "year_start_month" in values and (values["year_start_month"] or 1) != (
        held.year_start_month or 1
    ):
        raise BadRequestError("The month the year starts in does not change.")


def check_term(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    held = _now(ctx, BookTerm, record_id)

    def said(name: str) -> Any:
        return values[name] if name in values else getattr(held, name, None)

    kind = _now(ctx, BookKind, said("book_kind_id"))
    if kind is None or kind.period != Period.YEAR:
        if said("months") is None or said("residual_percent") is None:
            raise BadRequestError("Say the months and the rest value %.")
        return
    if said("months") is not None or said("residual_percent"):
        raise BadRequestError(
            "A kind written off by the year takes shares, not months or a rest value %."
        )
    if not said("first_percent") and not said("yearly_percent"):
        raise BadRequestError("Say a first year share or a yearly share.")
    if said("stays_amount") and not said("stays_currency"):
        raise BadRequestError("Say the currency of the sum that stays.")


__all__ = [
    "CONFIRM_FIGURES",
    "check_kind",
    "check_term",
    "confirmed",
    "rule_of",
    "stays_for",
]
