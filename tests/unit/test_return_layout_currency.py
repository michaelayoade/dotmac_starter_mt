"""A layout without the currency column is told so, not changed. Written new,
not run."""

from __future__ import annotations

from datetime import UTC, date, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_compliance_reporting import regulator_figures


@pytest.mark.parametrize(
    ("columns", "told"),
    [(("id", "value"), True), (("id", "value", "currency"), False), (("id",), False)],
)
def test_amounts_without_their_currency_are_a_hole(monkeypatch, columns, told) -> None:
    measure = SimpleNamespace(
        code="x.assets", label="Assets", meaning="", split_by=(), operation="sum"
    )
    reading = SimpleNamespace(value=5, amounts=(), currency="NGN", parts=())
    monkeypatch.setattr(regulator_figures, "measures", lambda: (measure,))
    monkeypatch.setattr(regulator_figures, "read", lambda *a, **k: reading)
    monkeypatch.setattr(regulator_figures, "resolve", lambda *a, **k: "x.assets")
    query = SimpleNamespace(
        viewer=None,
        columns=columns,
        period_start=date(2026, 1, 1),
        period_end=date(2026, 3, 31),
        moment=datetime(2026, 4, 9, tzinfo=UTC),
        zone=UTC,
    )

    rows, missing = regulator_figures._read(None, uuid4(), query)

    assert (len(rows) == 2) is told and bool(missing) is told
