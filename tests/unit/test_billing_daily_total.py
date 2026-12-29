"""A daily total is a sum of what was kept, each document in it once."""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from uuid import uuid4

from dotmac_accounting import refused_entry, totals_flow
from dotmac_billing import daily_total, money_commands
from dotmac_kernel.booking import KeptOrder
from dotmac_kernel.testing.stand_ins import stand_in


def _order(amount: str, part: str = "book") -> KeptOrder:
    entry = {
        "day": "2026-06-01",
        "currency": "NGN",
        "rate": None,
        "lines": [
            ["role:receivable", amount, "0", [], []],
            ["role:revenue", "0", amount, [], [["revenue_class", "x"]]],
        ],
    }
    ended = date(2026, 6, 3) if part == "end" else None
    return KeptOrder("billing", uuid4(), "posting", uuid4(), entry, part, ended)


def test_lines_are_summed_and_every_member_named() -> None:
    orders = [_order("10"), _order("5")]
    lines, members = daily_total.total_content(orders)
    assert lines == [
        ["role:receivable", "15", "0", [], []],
        ["role:revenue", "0", "15", [], [["revenue_class", "x"]]],
    ]
    assert sorted(m[2] for m in members) == sorted(str(o.order_id) for o in orders)


def test_a_taking_back_counts_with_its_sides_swapped_on_its_own_day() -> None:
    order = _order("10", "end")
    lines, _ = daily_total.total_content([order])
    assert ["role:receivable", "0", "10", [], []] in lines
    assert daily_total._day_of(order) == date(2026, 6, 3)


def test_totals_are_off_until_switched_on() -> None:
    assert daily_total.DAILY_TOTALS_ON.default is False


def test_what_the_ledger_holds_is_not_listed_as_kept(monkeypatch) -> None:
    ledger = SimpleNamespace(booked=lambda db, **said: "JV-1")
    monkeypatch.setattr(money_commands, "bound_ledger", lambda: ledger)
    assert money_commands._booked_here(None, uuid4(), uuid4())
    ledger.booked = lambda db, **said: None
    assert not money_commands._booked_here(None, uuid4(), uuid4())


def test_a_day_without_documents_makes_no_total(monkeypatch) -> None:
    monkeypatch.setattr(
        daily_total, "kept_not_sent", stand_in(daily_total.kept_not_sent, lambda *a: [])
    )
    monkeypatch.setattr(daily_total, "company_day", lambda *a: date(2026, 6, 2))
    assert daily_total.make_daily_totals(None, uuid4(), None) == 0


def test_a_document_sent_is_in_no_later_total(monkeypatch) -> None:
    """D-2249: without a restore these books never say the same documents again
    under another number: they are marked sent in the save that makes the total."""
    kept, stored = [_order("10"), _order("5")], []

    def mark(db, tenant_id, orders) -> None:
        for one in list(orders):
            kept.remove(one)

    for name, instead in {
        "kept_not_sent": lambda *a: list(kept),
        "mark_sent": mark,
        "company_day": lambda *a: date(2026, 6, 2),
        "_store": lambda *a: stored.append(a[7]),
        "_taken_back_from": lambda *a: [],
    }.items():
        real = getattr(daily_total, name)
        monkeypatch.setattr(daily_total, name, stand_in(real, instead))
    monkeypatch.setattr(daily_total.vat_sent, "facts", lambda: None)
    monkeypatch.setattr(daily_total.vat_sent, "words", lambda *a: {})
    assert daily_total.make_daily_totals(None, uuid4(), None) == 1
    kept.append(late := _order("7"))
    assert daily_total.make_daily_totals(None, uuid4(), None) == 1
    first, second = ({member[2] for member in members} for members in stored)
    assert second == {str(late.order_id)} and not first & second


def test_a_foreign_document_goes_by_itself_with_what_it_pays_off() -> None:
    paid = uuid4()
    order = _order("10")
    order.entry["lines"][0].append(["billing", "posting", str(paid)])
    lines, said = daily_total.single_content(order)
    assert [line[:3] for line in lines] == [
        ["role:receivable", "10", "0"],
        ["role:revenue", "0", "10"],
    ]
    assert all(len(line) == 5 for line in lines)
    assert said["document"] == ["posting", str(order.document_id)]
    assert said["settles"] == [[0, "billing", "posting", str(paid)]]


def test_a_taking_back_does_not_book_as_the_document() -> None:
    order = _order("10", "end")
    _, said = daily_total.single_content(order)
    # no identity and nothing paid off; only what it takes back (D-611)
    assert said == {"undoes": ["posting", str(order.document_id)]}


def test_the_receiver_keeps_what_is_taken_back_with_a_refused_entry() -> None:
    gone = uuid4()
    entry = totals_flow.entry_of_total(
        {
            "owner": "payables",
            "day": "2026-06-01",
            "currency": "USD",
            "rate": "1500",
            "lines": [["role:payable", "0", "10", [], []]],
            "undoes": ["supplier_payment", str(gone)],
        }
    )
    assert entry.undoes == ("payables", "supplier_payment", gone)
    assert refused_entry.entry_from(refused_entry.kept_form(entry)) == entry
