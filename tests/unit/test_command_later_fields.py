"""A field added to a command's value later leaves an older key answering the
same: it is left out of the fingerprint while at its default.

Written, not run.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from typing import Any, ClassVar
from uuid import UUID

import pytest
from dotmac_accounting.commands import DailyTotal
from dotmac_kernel import commands
from dotmac_kernel.booking import Entry, Line
from dotmac_kernel.idempotency import fingerprint_of
from dotmac_kernel.lists import ListContext


@dataclass(frozen=True)
class _Old:
    amount: int


@dataclass(frozen=True)
class _New:
    amount: int
    how: str = ""
    at_default_left_out: ClassVar[tuple[str, ...]] = ("how",)


def test_a_later_field_at_its_default_changes_nothing() -> None:
    ctx = SimpleNamespace(actor_id="somebody")

    def said(value: object) -> str:
        return commands._fingerprint(None, value, ctx)  # type: ignore[arg-type]

    assert said(_New(4000)) == said(_Old(4000))
    assert said(_New(4000, "bank_took")) != said(_Old(4000))


def _total(currency: str, rate: str | None) -> DailyTotal:
    """What another application sent before `Line.as_settled` was there."""
    invoice = UUID(int=7)
    return DailyTotal(
        "billing",
        Entry(
            date(2026, 11, 30),
            currency,
            (
                Line(
                    role="cash",
                    keys=(("destination", "GTB"),),
                    debit=Decimal("107.50"),
                ),
                Line(
                    role="receivable",
                    credit=Decimal("107.50"),
                    settles=("billing", "posting", invoice),
                ),
            ),
            None if rate is None else Decimal(rate),
        ),
        UUID(int=1),
        1,
    )


@pytest.mark.parametrize(("currency", "rate"), [("NGN", None), ("USD", "1500")])
def test_a_daily_total_of_before_is_the_same_request(
    currency: str, rate: str | None
) -> None:
    """D-2558: sent again under its old key it answers as it did; its lines have a
    field more now. A line that uses the field is another request."""
    total = _total(currency, rate)
    context: Any = SimpleNamespace(actor_id="the sender")
    ctx: ListContext = context
    command: Any = None

    before = asdict(total)
    for line in before["entry"]["lines"]:
        assert line.pop("as_settled") is False
    kept = fingerprint_of({"input": commands._plain(before), "actor": "the sender"})
    assert commands._fingerprint(command, total, ctx) == kept

    first, second = total.entry.lines
    asks = replace(
        total,
        entry=replace(total.entry, lines=(first, replace(second, as_settled=True))),
    )
    assert commands._fingerprint(command, asks, ctx) != kept
