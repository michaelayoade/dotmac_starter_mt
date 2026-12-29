"""A copy takes typed lines only (D-821, D-763). Not run yet."""

from __future__ import annotations

from types import SimpleNamespace

import dotmac_billing.invoice_draft as invoice_draft
import pytest
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.testing.stand_ins import stand_in


def _line(number: int, made: bool, what_for: str = "service") -> SimpleNamespace:
    return SimpleNamespace(
        line_number=number,
        description=f"line {number}",
        made_from_record=made,
        what_for=what_for,
    )


def test_lines_another_record_made_and_asset_sales_stay(monkeypatch) -> None:
    lines = [_line(1, False), _line(2, True), _line(3, False, "asset_sale")]
    monkeypatch.setattr(
        invoice_draft, "lines_of", stand_in(invoice_draft.lines_of, lambda *a: lines)
    )
    ctx = SimpleNamespace(db=None, tenant_id=None)
    assert invoice_draft._to_copy(ctx, None) == lines[:1]
    shown = invoice_draft._copy_works(ctx, "00000000-0000-0000-0000-000000000001", {})
    assert [row[1] for row in shown.rows] == [
        "Yes",
        "Left out: billed only once",
        "Left out: billed only once",
    ]


def test_nothing_typed_nothing_copied(monkeypatch) -> None:
    monkeypatch.setattr(
        invoice_draft,
        "lines_of",
        stand_in(invoice_draft.lines_of, lambda *a: [_line(1, True)]),
    )
    with pytest.raises(ActionRefused):
        invoice_draft._to_copy(SimpleNamespace(db=None, tenant_id=None), None)
