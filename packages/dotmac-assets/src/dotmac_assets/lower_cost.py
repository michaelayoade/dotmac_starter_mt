"""A further book that counts less cost than was paid, where a law counts only
part of it. Never the ledger's book; only before anything is written off."""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.lists import ActionField, ActionRefused, ListContext
from dotmac_kernel.money import DEFAULT_ROUNDING
from dotmac_kernel.record_kind import action as record_action
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import select

from dotmac_assets.models import (
    Asset,
    AssetBook,
    AssetValuation,
    BookKind,
    RunStatus,
    ValuationStatus,
    WriteOffLine,
    WriteOffRun,
)
from dotmac_assets.proof import proof_of
from dotmac_assets.service import _event
from dotmac_assets.settings import values_kept, values_on
from dotmac_assets.writeoff import money_step


def _word(code: str, english: str) -> LocalizedText:
    return LocalizedText(f"assets.lower_cost.{code}", english)


NO_BOOK: Final = _word("no_book", "The asset has no book of this kind")
STARTED: Final = _word("started", "Something is written off in this book already")
ABOVE: Final = _word("above", "Not below nought and not above what was paid")
WORDS: Final = (NO_BOOK, STARTED, ABOVE)


def _kinds(ctx: ListContext) -> list[tuple[str, str]]:
    return [
        (str(row.id), row.name)
        for row in ctx.db.execute(
            select(BookKind.id, BookKind.name)
            .where(BookKind.tenant_id == ctx.tenant_id, BookKind.active.is_(True))
            .order_by(BookKind.name)
        )
    ]


def _lower(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    db, tenant_id = ctx.db, ctx.tenant_id
    db.scalar(
        select(Asset.id)
        .where(Asset.tenant_id == tenant_id, Asset.id == record_id)
        .with_for_update()
    )
    book = db.scalar(
        select(AssetBook)
        .where(
            AssetBook.tenant_id == tenant_id,
            AssetBook.asset_id == record_id,
            AssetBook.book_kind_id == UUID(str(values["book_kind_id"])),
            AssetBook.status == "active",
        )
        .with_for_update()
    )
    if book is None or not values_on(db, tenant_id):
        raise ActionRefused(NO_BOOK)
    drafted = db.scalar(
        select(WriteOffLine.id)
        .join(WriteOffRun, WriteOffRun.id == WriteOffLine.run_id)
        .where(
            WriteOffLine.tenant_id == tenant_id,
            WriteOffLine.book_id == book.id,
            WriteOffRun.status.in_((RunStatus.DRAFT, RunStatus.BOOKED)),
        )
        .limit(1)
    )
    assessed = db.scalar(
        select(AssetValuation.id)
        .where(
            AssetValuation.tenant_id == tenant_id,
            AssetValuation.asset_id == record_id,
            AssetValuation.book_kind_id == book.book_kind_id,
            AssetValuation.status == ValuationStatus.BOOKED,
        )
        .limit(1)
    )
    if book.written_off or book.months_taken or drafted or assessed:
        raise ActionRefused(STARTED)
    step = money_step(book.currency_code)
    cost = Decimal(str(values["cost"])).quantize(step, rounding=DEFAULT_ROUNDING)
    if not 0 <= cost <= book.booked_cost:
        raise ActionRefused(ABOVE)
    book.cost_proof = proof_of(db, tenant_id, values.get("proof"))
    book.lower_reason = str(values["why"]).strip()[:500]
    book.cost = book.told_cost = cost
    rest = (
        Decimal(str(book.yearly["stays"]))
        if book.yearly is not None
        else cost * (book.residual_percent or 0) / 100
    )
    book.residual_value = min(rest.quantize(step, rounding=DEFAULT_ROUNDING), cost)
    _event(
        db,
        tenant_id=tenant_id,
        asset_id=record_id,
        event_type="asset_book_cost_lowered",
        actor_id=UUID(str(ctx.actor_id)),
        source_id=book.id,
        notes=f"{cost} of {book.booked_cost} {book.currency_code}: {book.lower_reason}",
    )
    db.flush()


LOWER_COST: Final = record_action(
    "lower_cost",
    LocalizedText("assets.asset.lower_cost", "Count less cost in a book"),
    "assets.asset.cost",
    _lower,
    ask=(
        ActionField(
            "book_kind_id",
            _word("kind", "Book kind"),
            "select",
            required=True,
            options=_kinds,
        ),
        ActionField("cost", _word("cost", "Cost that counts"), "number", required=True),
        ActionField(
            "why", _word("why", "Why less counts"), required=True, max_length=500
        ),
        ActionField("proof", _word("proof", "File or reference"), max_length=200),
    ),
    when=values_kept,
    refusals=WORDS,
)

__all__ = ["LOWER_COST"]
