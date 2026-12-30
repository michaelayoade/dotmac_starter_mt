"""Pay for the next period: the rules, one at a time (written from them)."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from dotmac_kernel.money import Money, currency
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_money_flows.period_port import PeriodOwed
from dotmac_subscriptions import next_hold, next_period, renewal_reads
from dotmac_subscriptions.settings import BUY_AHEAD
from dotmac_subscriptions.statuses import NotCharged, PriceSource

NOW = datetime(2027, 1, 10, tzinfo=UTC)


def _money(value: int) -> Money:
    return Money.of(value, currency("NGN"))


def _terms(**changed: Any) -> tuple[Any, Any, Any]:
    account, offer = uuid4(), uuid4()
    contract = SimpleNamespace(status="active", billing_account_id=account)
    row = SimpleNamespace(
        billing_account_id=account,
        offer_id=offer,
        quantity=Decimal(1),
        unit_price=Decimal(10000),
    )
    line = SimpleNamespace(
        quantity=Decimal(1), unit_price=Decimal(10000), price_source="list"
    )
    for name, value in changed.items():
        target = contract if hasattr(contract, name) else line
        setattr(target, name, value)
    return contract, row, line


def test_it_is_off_at_the_start() -> None:
    assert BUY_AHEAD.default is False


@pytest.mark.parametrize(
    ("changed", "why"),
    [
        ({}, None),
        # a new list price is held to what was said at the press
        ({"unit_price": Decimal(12000)}, None),
        (
            {"unit_price": Decimal(12000), "price_source": PriceSource.agreed},
            "the plan, price or quantity changed",
        ),
        ({"quantity": Decimal(2)}, "the plan, price or quantity changed"),
        ({"status": "cancelled"}, "the service ended"),
        ({"billing_account_id": uuid4()}, "the service moved to another account"),
    ],
)
def test_what_keeps_money_paid_ahead(monkeypatch, changed: dict, why: str) -> None:
    contract, row, line = _terms(**changed)
    monkeypatch.setattr(next_hold, "offer_of", lambda db, one: row.offer_id)
    assert next_hold.why_not_kept(None, contract, row, line) == why


def test_a_change_of_plan_gives_it_back(monkeypatch) -> None:
    contract, row, line = _terms()
    monkeypatch.setattr(next_hold, "offer_of", lambda db, one: uuid4())
    said = next_hold.why_not_kept(None, contract, row, line)
    assert said == "the plan, price or quantity changed"


def _ctx() -> Any:
    db = SimpleNamespace(refresh=lambda row, **k: None, flush=lambda: None)
    return SimpleNamespace(db=db, tenant_id=uuid4(), now=NOW)


def _row(state: str = "held") -> Any:
    return SimpleNamespace(
        id=uuid4(),
        billing_account_id=uuid4(),
        hold_id=uuid4(),
        state=state,
        why=None,
        ended_at=None,
    )


@pytest.mark.parametrize("why", ["taken back", "the service ended"])
def test_giving_back_lets_the_hold_go_once(monkeypatch, why: str) -> None:
    released, told = [], []
    monkeypatch.setattr(
        next_hold, "lock_account", stand_in(next_hold.lock_account, lambda *a: None)
    )
    monkeypatch.setattr(
        next_hold,
        "release_next_period",
        stand_in(next_hold.release_next_period, lambda *a, **k: released.append(a)),
    )
    monkeypatch.setattr(next_hold, "ON_GIVEN_BACK", [lambda *a: told.append(a)])
    row, ctx = _row(), _ctx()
    assert next_hold.release(ctx, row, "given_back", why)
    assert row.state == "given_back" and row.why == why
    assert not next_hold.release(ctx, row, "given_back", why)
    assert len(released) == len(told) == 1


def test_a_press_nobody_paid_ends_without_a_word(monkeypatch) -> None:
    told: list[Any] = []
    monkeypatch.setattr(
        next_hold, "lock_account", stand_in(next_hold.lock_account, lambda *a: None)
    )
    monkeypatch.setattr(next_hold, "ON_GIVEN_BACK", [lambda *a: told.append(a)])
    row = _row("waiting")
    assert next_hold.release(_ctx(), row, "given_back", next_hold.NO_PAYMENT)
    assert told == []


@pytest.mark.parametrize(
    ("answer", "why"),
    [
        ("paid", None),
        ("needs_a_look", NotCharged.needs_a_look),
        ("waiting", NotCharged.waiting_for_money),
    ],
)
def test_money_stays_held_where_the_charge_cannot_be_made(
    monkeypatch, answer: str, why: Any
) -> None:
    undone = []

    class _Save:
        def __enter__(self) -> None:
            return None

        def __exit__(self, kind: Any, *rest: Any) -> None:
            undone.append(kind is not None)

    monkeypatch.setattr(
        next_hold, "release", stand_in(next_hold.release, lambda *a, **k: True)
    )
    monkeypatch.setattr(
        next_hold,
        "ask_for_charges",
        lambda ctx, charges, key: (SimpleNamespace(state=answer),),
    )
    db = SimpleNamespace(begin_nested=_Save, add=lambda row: None, flush=lambda: None)
    ctx = SimpleNamespace(db=db)
    done = next_hold.take_paid_ahead(ctx, _row(), object(), object(), NOW)
    assert done == why and undone == [why is not None]


def test_a_returned_payment_gives_the_record_back(monkeypatch) -> None:
    told: list[Any] = []
    row = _row()
    found = SimpleNamespace(one_or_none=lambda: row)
    db = SimpleNamespace(scalars=lambda said: found, flush=lambda: None)
    monkeypatch.setattr(next_period, "ON_GIVEN_BACK", [lambda *a: told.append(a)])
    next_period.OWNER.let_go(db, uuid4(), row.hold_id)
    assert (row.state, row.why) == ("given_back", "the money did not stay")
    assert len(told) == 1


def test_taking_back_with_nothing_paid_ahead_is_refused(monkeypatch) -> None:
    from dotmac_kernel.exceptions import ConflictError

    monkeypatch.setattr(
        next_period, "_live_of", stand_in(next_period._live_of, lambda *a: [])
    )
    with pytest.raises(ConflictError):
        next_period.take_back(_ctx(), uuid4(), right="x")


@pytest.mark.parametrize(("state", "waits"), [("waiting", True), ("held", False)])
def test_only_a_record_still_waiting_takes_money(state: str, waits: bool) -> None:
    row = SimpleNamespace(
        billing_account_id=uuid4(),
        line_key=uuid4(),
        number=4,
        total=Decimal(10750),
        currency="NGN",
        state=state,
    )
    owed = next_period._owed(row)
    assert isinstance(owed, PeriodOwed)
    assert (owed.total, owed.waiting) == (_money(10750), waits)


def test_pressing_twice_says_it_is_paid(monkeypatch) -> None:
    from dotmac_kernel.exceptions import ConflictError

    held = SimpleNamespace(state="held", number=4)
    line = SimpleNamespace(contract_line_key=uuid4())
    said = next_period.Quote(
        line, 4, date(2027, 2, 1), _money(10000), _money(10750), False
    )
    contract = SimpleNamespace(billing_account_id=uuid4())
    monkeypatch.setattr(
        next_period, "quote", stand_in(next_period.quote, lambda *a: said)
    )
    monkeypatch.setattr(
        next_period, "lock_account", stand_in(next_period.lock_account, lambda *a: None)
    )
    monkeypatch.setattr(
        next_period,
        "live_period",
        stand_in(next_period.live_period, lambda *a, **k: held),
    )
    db = SimpleNamespace(get=lambda *a: contract)
    ctx = SimpleNamespace(db=db, tenant_id=uuid4(), now=NOW)
    with pytest.raises(ConflictError, match="already paid"):
        next_period.buy(ctx, uuid4(), right="x", code="buy_next_period")


def test_what_is_held_is_not_counted_as_money_still_needed(monkeypatch) -> None:
    line = uuid4()
    held = SimpleNamespace(state="held", number=4, total=Decimal(10000))
    monkeypatch.setattr(renewal_reads, "live_period", lambda db, t, key: held)
    rows = [SimpleNamespace(contract_line_key=line, number=3)]
    assert renewal_reads.held_for(None, None, rows) == 10000
    charge = SimpleNamespace(
        contract_line_ref=str(line),
        key=SimpleNamespace(source_fact_version="4"),
    )
    assert renewal_reads._held_of(None, None, charge) == 10000
    charge.key.source_fact_version = "5"  # another period than the one paid
    assert renewal_reads._held_of(None, None, charge) == 0


def test_two_services_with_money_for_one(monkeypatch) -> None:
    def item(name: str, day: int) -> Any:
        return renewal_reads.Item(name, date(2027, 2, day), Decimal(10000), True)

    played = renewal_reads.Ahead(
        _money(10000), (item("a", 1), item("b", 2)), frozenset()
    )
    assert played.to_add(lambda one: one.contract_id == "a") == _money(0)
    assert played.to_add(lambda one: one.contract_id == "b") == _money(10000)


@pytest.mark.parametrize(
    ("left", "free", "there"),
    [
        (4000, 4000, 4000),  # ask only the difference
        (20000, 20000, 10750),  # nought left: no payment asked
        (None, 4000, 0),  # an earlier renewal's amount isn't known
        (-1, 4000, 0),
    ],
)
def test_only_what_is_not_there_already_is_asked(
    monkeypatch, left: int | None, free: int, there: int
) -> None:
    from dotmac_subscriptions import next_period

    said = None if left is None else SimpleNamespace(amount=Decimal(left))
    monkeypatch.setattr(
        next_period,
        "free_for",
        stand_in(next_period.free_for, lambda *a: (None, None, said)),
    )
    monkeypatch.setattr(
        next_period,
        "free_to_hold",
        stand_in(next_period.free_to_hold, lambda *a: Decimal(free)),
    )
    contract = SimpleNamespace(tenant_id=uuid4(), billing_account_id=uuid4())
    quoted = SimpleNamespace(paid_until=date(2027, 2, 1), total=_money(10750))
    assert next_period._on_account(None, contract, quoted) == there


def test_money_that_could_not_be_held_is_said_to_the_customer(monkeypatch) -> None:
    told: list[Any] = []
    row = _row("waiting")
    monkeypatch.setattr(
        next_period, "why_stale", stand_in(next_period.why_stale, lambda *a: None)
    )
    monkeypatch.setattr(next_period, "ON_GIVEN_BACK", [lambda *a: told.append(a)])
    monkeypatch.setattr(next_period.OWNER, "_row", lambda *a: row)
    db = SimpleNamespace(flush=lambda: None)
    next_period.OWNER.not_held(db, uuid4(), row.id)
    assert (row.state, row.why) == (
        "given_back",
        "the payment did not cover the price",
    )
    assert len(told) == 1
