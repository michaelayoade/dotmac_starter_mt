"""VAT on a claim's receipt and the tax register."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest
from dotmac_expenses import booking_claims, tax_link
from dotmac_expenses.contracts import InvalidLifecycle
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_tax import TaxRuleViolation

DAY = date(2026, 12, 27)
AT = datetime(2026, 12, 27, 9, 0, tzinfo=UTC)


def test_a_cancelled_claim_takes_each_line_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    taken: list[str] = []
    monkeypatch.setattr(
        tax_link,
        "take_back_charged",
        stand_in(
            tax_link.take_back_charged, lambda db, **kw: taken.append(kw["source_ref"])
        ),
    )
    monkeypatch.setattr(booking_claims, "_TAX", [tax_link._Register()])
    lines = [SimpleNamespace(id=uuid.uuid4()) for _ in range(2)]

    booking_claims.take_back_tax(
        None, uuid.uuid4(), SimpleNamespace(lines=lines), DAY, AT
    )

    assert taken == [f"expenses.claim_line:{line.id}" for line in lines]


def test_what_is_booked_is_what_the_register_says(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        tax_link,
        "record_charged",
        stand_in(
            tax_link.record_charged,
            lambda db, **_: SimpleNamespace(amount=Decimal("37.50")),
        ),
    )
    said = {
        "line_id": uuid.uuid4(),
        "code_id": uuid.uuid4(),
        "day": DAY,
        "base": Decimal("1000.00"),
        "tax": Decimal("75.00"),
        "code": "NGN",
        "evidence": "CLM-1",
        "at": AT,
    }

    tax_link._Register().record(None, uuid.uuid4(), claimed=Decimal("37.50"), **said)
    with pytest.raises(InvalidLifecycle):
        tax_link._Register().record(
            None, uuid.uuid4(), claimed=Decimal("75.00"), **said
        )


def test_the_registers_refusal_is_said_as_the_claims(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse(*_a: object, **_k: object) -> None:
        raise TaxRuleViolation("the tax is more than its rate gives")

    monkeypatch.setattr(
        tax_link, "record_charged", stand_in(tax_link.record_charged, refuse)
    )
    undone: list = []
    db = SimpleNamespace(
        begin_nested=lambda: SimpleNamespace(rollback=lambda: undone.append(True))
    )

    with pytest.raises(InvalidLifecycle, match="Line 2: the tax is more"):
        tax_link._Register().check(
            db,
            uuid.uuid4(),
            number=2,
            line_id=uuid.uuid4(),
            code_id=uuid.uuid4(),
            day=DAY,
            base=Decimal("10.00"),
            tax=Decimal("9.00"),
            code="NGN",
            at=AT,
        )
    assert undone


def test_claims_tax_is_in_the_daily_check() -> None:
    from dotmac_expenses.money_checks import TOTALS

    (total,) = TOTALS
    assert (total.code, total.owner, total.own, total.tax) == (
        "expenses.tax",
        "expenses",
        True,
        True,
    )
