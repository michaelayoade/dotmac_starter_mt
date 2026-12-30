"""Which line's money went back, on an invoice of several lines."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_billing import charge_queries
from dotmac_kernel.cache import TenantScope

_APRIL = datetime(2026, 4, 1, tzinfo=UTC)


def _line(total: str, service: bool = False) -> tuple:
    """A line and its charge. A one-time price carries a period too; its owner
    says it is never used."""
    line = SimpleNamespace(id=uuid4(), total_amount=Decimal(total), minor_units=2)
    return line, SimpleNamespace(period_start=_APRIL, service=service)


@pytest.fixture(autouse=True)
def _owner(monkeypatch) -> None:
    monkeypatch.setattr(
        charge_queries,
        "_in_use_from",
        lambda db, t, charge: None if charge.service else charge_queries.NEVER_IN_USE,
    )


class _Db:
    def __init__(self, gone: str, lines: list, notes: list) -> None:
        bounce = SimpleNamespace(amount=Decimal(gone), credit_note_id="bounce")
        self._rows = iter(([bounce], lines))
        self._notes = notes

    def execute(self, _statement):
        found = next(self._rows)
        return SimpleNamespace(all=lambda: found)

    def scalars(self, _statement):
        return SimpleNamespace(all=lambda: self._notes)


@pytest.mark.parametrize(
    ("gone", "period", "parts"),
    [
        # no period: the last line first, then the one before
        ("40", False, ("30", "10")),
        ("5", False, ("5", "0")),
        ("80", False, ("30", "20")),
        # half of 150 went back, 100 of it a period's: 25 is the two lines'
        ("75", True, ("25", "0")),
        ("150", True, ("30", "20")),
    ],
)
def test_what_went_back_comes_off_the_last_line_first(gone, period, parts) -> None:
    lines = [_line("30"), _line("20")] + ([_line("100", True)] if period else [])
    for (line, _), part in zip(lines, parts, strict=False):
        db = _Db(gone, lines, ["bounce"])
        assert charge_queries._gone(db, TenantScope(uuid4()), uuid4(), line) == (
            Decimal(part),
            0,
        )


def test_a_persons_credit_note_leaves_it_to_a_person() -> None:
    lines = [_line("30"), _line("20")]
    db = _Db("40", lines, ["bounce", "a person's"])
    assert charge_queries._gone(db, TenantScope(uuid4()), uuid4(), lines[0][0]) == (
        0,
        Decimal(40),
    )
