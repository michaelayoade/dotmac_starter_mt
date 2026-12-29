"""The report's values add up to the account they are set against."""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

from dotmac_procurement import unbilled

SUPPLIER = uuid.UUID(int=7)


def _delivery(number: str, value: str, stocked: bool = True) -> dict:
    return {
        "supplier": SUPPLIER,
        "order": "PO-1",
        "receipt_id": number,
        "receipt": number,
        "since": date(2026, 1, 1),
        "quantity": Decimal(1),
        "value": Decimal(value),
        "stocked": stocked,
    }


def test_the_values_add_up_to_the_account(monkeypatch) -> None:
    deliveries = [_delivery("GR-1", "100"), _delivery("GR-2", "30", stocked=False)]
    entries = [("GR-1", "goods_receipt", Decimal(90)), ("J-1", "manual", Decimal(5))]
    monkeypatch.setattr(
        unbilled, "_open_deliveries", lambda *a: (deliveries, {SUPPLIER: ["PO-2"]}, [])
    )
    parts = {
        "payables": SimpleNamespace(
            suppliers_of=lambda *a: {}, price_left=lambda *a: {}
        ),
        "inventory": SimpleNamespace(
            account=lambda *a: uuid.uuid4(), causes=lambda *a: {}
        ),
        "accounting": SimpleNamespace(
            entries=lambda *a: entries,
            same_type=lambda db, tenant, used, today: used,
        ),
    }
    monkeypatch.setattr(unbilled, "_parts", lambda: parts)
    monkeypatch.setattr(
        unbilled, "_suppliers_of", lambda *a: ({"GR-1": SUPPLIER}, {"GR-1"})
    )
    answers = iter([[(SUPPLIER, "Supplies")]])
    db = SimpleNamespace(
        execute=lambda query: SimpleNamespace(all=lambda rows=next(answers): rows),
        scalars=lambda query: [],
    )

    rows = unbilled.rows_on(db, uuid.uuid4(), date(2026, 1, 11))

    assert sum(row["value"] for row in rows) == Decimal(95)
    assert [row["outside"] for row in rows[:2]] == [Decimal(0), Decimal(30)]
    assert rows[0]["days"] == Decimal(10)
    assert rows[2]["value"] == Decimal(-10)
    assert rows[2]["cause"] == "billed before the goods came: PO-2"
    assert rows[3]["cause"] == "written outside buying: manual"


def test_each_receiving_account_is_read_and_no_cost_account(monkeypatch) -> None:
    today, earlier, cost = (uuid.UUID(int=n) for n in (1, 2, 3))
    held = {
        today: [("GR-1", "goods_receipt", Decimal(100))],
        earlier: [("GR-2", "goods_receipt", Decimal(30))],
        cost: [("J-9", "manual", Decimal(-500))],
    }
    deliveries = [_delivery("GR-1", "100"), _delivery("GR-2", "30")]
    parts = {
        "payables": SimpleNamespace(
            suppliers_of=lambda *a: {}, price_left=lambda *a: {}
        ),
        "inventory": SimpleNamespace(account=lambda *a: today, causes=lambda *a: {}),
        "accounting": SimpleNamespace(
            entries=lambda db, tenant, account: held[account],
            same_type=lambda db, tenant, used, like: set(used) - {cost},
        ),
    }
    monkeypatch.setattr(unbilled, "_parts", lambda: parts)
    monkeypatch.setattr(unbilled, "_open_deliveries", lambda *a: (deliveries, {}, []))
    monkeypatch.setattr(
        unbilled,
        "_suppliers_of",
        lambda *a: ({"GR-1": SUPPLIER, "GR-2": SUPPLIER}, {"GR-1", "GR-2"}),
    )
    answers = iter([[(SUPPLIER, "Supplies")]])
    # the deliveries' own accounts, then the order lines billed ahead (none)
    said = iter([[earlier, cost], []])
    db = SimpleNamespace(
        execute=lambda query: SimpleNamespace(all=lambda rows=next(answers): rows),
        scalars=lambda query: next(said),
    )

    rows = unbilled.rows_on(db, uuid.uuid4(), date(2026, 1, 11))

    # two deliveries, both on their accounts, and nothing left to explain
    assert [row["value"] for row in rows] == [Decimal(100), Decimal(30)]
