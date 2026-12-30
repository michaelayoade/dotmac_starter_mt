"""An asset's words as their column gives them back are the words themselves, in
text and in a comparison (D-2470). It read "DisposalStatus.BOOKED", so a booked
sale was listed as wrong and an open month showed no write-off.

Written new, not run. Each word goes through the real column's own type. Stand-ins:
the database's rows and billing's figures.
"""

from __future__ import annotations

import enum
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from dotmac_assets import contracts, month, sale
from dotmac_assets.models import Asset, AssetDisposal
from dotmac_kernel.list_action import ActionRefused
from sqlalchemy.dialects import postgresql

_CLASSES = [
    contracts.AssetState,
    contracts.AssetCondition,
    contracts.AssignmentStatus,
    contracts.MaintenanceKind,
    contracts.MaintenanceStatus,
    contracts.DisposalMethod,
    contracts.DisposalStatus,
    contracts.AnotherPrice,
]
_NOW = datetime(2026, 6, 3, tzinfo=UTC)


def _kept(model: Any, column: str, word: str) -> Any:
    """What a read of the column gives for the stored word."""
    dialect = postgresql.dialect()
    kind = model.__table__.c[column].type.dialect_impl(dialect)
    read = kind.result_processor(dialect, None)
    return read(word) if read else word


@pytest.mark.parametrize("words", _CLASSES)
def test_a_word_in_text_is_the_stored_word(words: type[enum.StrEnum]) -> None:
    assert all(str(one) == f"{one}" == one.value for one in words)


@pytest.mark.parametrize("state", list(contracts.AssetState))
def test_a_state_read_back_is_its_word(state: contracts.AssetState) -> None:
    assert str(_kept(Asset, "state", state.value)) == state.value


def _sold(status: str, number: str | None = None) -> AssetDisposal:
    return AssetDisposal(
        id=uuid4(),
        status=_kept(AssetDisposal, "status", status),
        method="sale",
        proceeds=Decimal("300000.00"),
        invoice_draft_id=uuid4(),
        invoice_ref=number,
        updated_at=_NOW,
    )


def _wrong(monkeypatch, row: AssetDisposal, standing: str) -> list[Decimal]:
    figures = sale.SaleFigures("INV-1", Decimal("300000.00"), "NGN", standing)
    monkeypatch.setattr(
        sale, "partner", lambda: SimpleNamespace(figures=lambda *a: figures)
    )
    db: Any = SimpleNamespace(scalars=lambda query: [row])
    return [found.amount for found in sale.waiting_rows(db, uuid4())]


def test_only_a_sale_that_is_wrong_is_listed(monkeypatch) -> None:
    whole = [Decimal("300000.00")]
    assert _wrong(monkeypatch, _sold("approved"), "issued") == whole
    assert _wrong(monkeypatch, _sold("booked", "INV-1"), "issued") == []
    assert _wrong(monkeypatch, _sold("completed", "INV-1"), "issued") == []
    # booked, and the invoice was taken back since
    assert _wrong(monkeypatch, _sold("booked", "INV-1"), "void") == whole


def test_the_month_counts_an_asset_in_use(monkeypatch) -> None:
    monkeypatch.setattr(month, "written_off_states", lambda *a: {"in_service"})
    rows = [
        SimpleNamespace(currency_code="NGN", state=_kept(Asset, "state", state))
        for state in ("in_service", "in_service", "retired")
    ]
    db: Any = SimpleNamespace(execute=lambda query: rows)
    said = month.MONTH_ITEMS.target.open_in(
        db, uuid4(), date(2026, 5, 1), date(2026, 5, 31)
    )
    assert said == [("Write-off not booked: 2 assets in NGN", "", "")]


def test_an_invoice_is_made_only_of_a_sale_agreed(monkeypatch) -> None:
    """The command's own look, after the button's: two at once reach it. One that
    is agreed goes on to the next question, whether values are kept."""
    monkeypatch.setattr(sale, "partner", lambda: SimpleNamespace())
    monkeypatch.setattr(sale, "values_on", lambda *a: False)
    ctx: Any = SimpleNamespace(db=None, tenant_id=uuid4())
    for status, said in (
        ("requested", sale.NOT_A_SALE),
        ("booked", sale.NOT_A_SALE),
        ("approved", sale.NO_VALUES),
    ):
        row = _sold(status)
        monkeypatch.setattr(sale, "_record", lambda *a, row=row: row)
        with pytest.raises(ActionRefused) as refused:
            sale._invoice(ctx, str(row.id), {})
        assert refused.value.word == said


def test_a_sale_agreed_is_offered_an_invoice(monkeypatch) -> None:
    monkeypatch.setattr(sale, "partner", lambda: SimpleNamespace())
    agreed = {
        "method": contracts.DisposalMethod.SALE,
        "status": contracts.DisposalStatus.APPROVED,
    }
    assert sale._offered(agreed)
    assert not sale._offered(agreed | {"status": contracts.DisposalStatus.BOOKED})
