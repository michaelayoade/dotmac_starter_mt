"""Money that went back, with the sixth money reading's amounts (V2, V5, V5b, V8,
V9)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from dotmac_billing import money_back
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.money import Money, currency
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_money_flows import charging
from dotmac_subscriptions import charges

from tests.subscription_charges import patch_charges

TENANT = uuid.uuid4()
NGN = currency("NGN")


def _at(month: int, day: int = 1) -> datetime:
    return datetime(2026, month, day, tzinfo=UTC)


def _ngn(amount: str) -> Money:
    return Money.of(Decimal(amount), NGN)


def test_v2_a_voided_one_time_price_said_to_be_billed_again_is_asked(
    monkeypatch,
) -> None:
    contract = SimpleNamespace(
        id=TENANT,
        status="active",
        held_for_payment=False,
        setup_asked_again=["v0:20000.00"],
        bounce_told={},
    )
    found = [[contract], []]  # the contracts, then no plan changes
    db = SimpleNamespace(scalars=lambda *a: _Rows(found.pop(0)))
    again = SimpleNamespace(contract_line_ref=str(TENANT), price=_ngn("20000.00"))
    patch_charges(
        monkeypatch,
        "_setup_charge",
        lambda *a: SimpleNamespace(key=charges._setup_key(TENANT)),
    )
    patch_charges(monkeypatch, "_unclear", lambda *a: Decimal(0))
    patch_charges(monkeypatch, "_owed_again", lambda *a: Decimal(0))
    patch_charges(monkeypatch, "charge_state", lambda *a: None)
    patch_charges(monkeypatch, "read_charge", lambda db, t, key: again)
    report = SimpleNamespace(asked=[], charges=[])
    assert charges._came_back(db, TENANT, TENANT, report, False) == [again]
    assert report.charges == [(TENANT, again)]


class _Rows(list):
    def all(self):
        return self


def test_v5_two_bounces_ask_the_used_days_once(monkeypatch) -> None:
    """April, 10,000 paid by 4,000 and 6,000. 27 days used are worth 9,000: the
    two bounces ask 2,000 and 7,000, not 2,000 and 9,000."""
    invoice = SimpleNamespace(
        id=uuid.uuid4(),
        grand_total=Decimal(10000),
        billing_account_id=TENANT,
        timezone="UTC",
        minor_units=2,
        currency="NGN",
    )
    credited = [Decimal(4000), Decimal(10000)]
    kept: list = []
    db = SimpleNamespace(
        scalar=lambda *a: sum((row.used_unpaid for row in kept), Decimal(0)),
        add=kept.append,
        flush=lambda: None,
    )
    periods = {(_at(4), _at(5)): Decimal(10000)}
    monkeypatch.setattr(
        money_back, "credited_lines", stand_in(money_back.credited_lines, lambda *a: {})
    )
    monkeypatch.setattr(
        money_back, "_periods", stand_in(money_back._periods, lambda *a: periods)
    )
    monkeypatch.setattr(
        money_back,
        "_credited",
        stand_in(money_back._credited, lambda *a: (credited.pop(0), 0)),
    )
    monkeypatch.setattr(
        money_back.credit_waits,
        "waiting_amount",
        stand_in(money_back.credit_waits.waiting_amount, lambda *a: 0),
    )
    monkeypatch.setattr(
        money_back, "_chosen", stand_in(money_back._chosen, lambda *a: False)
    )
    monkeypatch.setattr(
        money_back,
        "_document_non_cash_applied",
        stand_in(money_back._document_non_cash_applied, lambda *a, **k: 0),
    )
    monkeypatch.setattr(
        money_back, "_started", stand_in(money_back._started, lambda *a: {})
    )
    monkeypatch.setattr(
        money_back, "_next_began", lambda db, t, invoice, starts, at: at
    )
    for day in (25, 28):
        money_back._record_paid_time(
            db,
            TenantScope(TENANT),
            invoice,
            at=_at(4, day),
            never_came_in=True,
            source_ref=f"bounce-{day}",
        )
    assert [row.used_unpaid for row in kept] == [Decimal(2000), Decimal(7000)]


@pytest.mark.parametrize(
    ("share", "given"), [(Decimal(1), "2666.67"), (Decimal("0.5"), "1333.33")]
)
def test_v5b_a_shortened_periods_days_are_worth_what_they_were(
    monkeypatch, share, given
) -> None:
    """April 10,000, 4,000 went back or was refunded: paid until the 19th. Ended
    on the 11th: 8 of 30 days, not 8 of 18 (4,444.44). At a smaller plan, the
    share given up."""
    billed = SimpleNamespace(
        invoice_id=uuid.uuid4(),
        voided=False,
        credited_in_full=False,
        period_starts_at=_at(4),
        period_ends_at=_at(4, 19),
        original_ends_at=_at(5),
        total_amount=_ngn("10000.00"),
    )
    monkeypatch.setattr(
        charging, "_billed", stand_in(charging._billed, lambda *a: billed)
    )
    monkeypatch.setattr(
        charging,
        "_today_total",
        stand_in(charging._today_total, lambda *a: billed.total_amount.amount),
    )
    monkeypatch.setattr(charging, "company_day", lambda db, t, m: m.date())
    monkeypatch.setattr(charging, "charge_ref_for", lambda key: "ref")
    monkeypatch.setattr(
        charging,
        "run_billing",
        stand_in(charging.run_billing, lambda db, scope, right, command, **k: command),
    )
    ctx = SimpleNamespace(db=None, tenant_id=TENANT, actor_id=TENANT, now=_at(4, 11))
    note = charging.credit_unused(ctx, None, _at(4, 11), "ended", share=share)
    assert note.total == _ngn(given)


def _no_order(monkeypatch) -> None:
    """The charges here are of no order (D-932 asks the order's share)."""
    monkeypatch.setattr(
        charging, "_source", lambda key: SimpleNamespace(read=lambda *a: None)
    )
    monkeypatch.setattr(
        charging, "order_held", stand_in(charging.order_held, lambda *a: None)
    )


@pytest.mark.parametrize(
    ("money", "needs", "beside", "there"),
    [
        ("10000", None, 0, True),
        ("10000", "11000", 0, False),  # the price has gone up
        ("10000", None, 1, False),  # two services, money for one
        ("20000", None, 1, True),
    ],
)
def test_v8_the_money_is_there_only_for_all_of_it(
    monkeypatch, money, needs, beside, there
) -> None:
    _no_order(monkeypatch)
    billed = SimpleNamespace(total_amount=_ngn("10000.00"))
    monkeypatch.setattr(
        charging, "_billed", stand_in(charging._billed, lambda *a: billed)
    )
    monkeypatch.setattr(
        charging,
        "_today_total",
        stand_in(charging._today_total, lambda *a: billed.total_amount.amount),
    )
    monkeypatch.setattr(charging, "GetFundingAvailabilityV1", lambda *a: None)
    monkeypatch.setattr(
        charging,
        "get_funding_availability",
        stand_in(
            charging.get_funding_availability,
            lambda *a, **k: SimpleNamespace(unrestricted=_ngn(money)),
        ),
    )
    monkeypatch.setattr(
        charging,
        "free_money",
        stand_in(charging.free_money, lambda *a, **k: Decimal(money)),
    )
    assert (
        charging.covers_again(
            None,
            TENANT,
            TENANT,
            None,
            needs=None if needs is None else Decimal(needs),
            beside=[None] * beside,
        )
        is there
    )


@pytest.mark.parametrize(("ends", "counted"), [(_at(4, 2), 1), (_at(5), 0)])
def test_v8_the_other_services_that_run_out_by_then_are_counted(
    monkeypatch, ends, counted
) -> None:
    other = SimpleNamespace(
        contract_line_key=uuid.uuid4(), contract_id=TENANT, free=False, moved_days=0
    )
    asked: dict = {}
    db = SimpleNamespace(scalars=lambda *a: _Rows([other]))
    patch_charges(monkeypatch, "_setting", lambda *a: 3)
    patch_charges(monkeypatch, "live_period", lambda *a: None)
    patch_charges(monkeypatch, "never_stopped_for_money", lambda *a: False)
    patch_charges(monkeypatch, "_row_key", lambda row: row.contract_line_key)
    patch_charges(
        monkeypatch,
        "line_state",
        lambda *a: SimpleNamespace(state="paid", ends_at=ends),
    )
    patch_charges(monkeypatch, "covers_again", lambda *a, **k: asked.update(k) or False)
    contract = SimpleNamespace(billing_account_id=TENANT)
    row = SimpleNamespace(contract_line_key=uuid.uuid4(), number=1)
    other.number = 1
    patch_charges(monkeypatch, "_row_key", lambda row: row.contract_line_key)
    charges.money_is_there(
        db, TENANT, contract, row, _at(4) + timedelta(hours=1), Decimal(11000)
    )
    assert len(asked["beside"]) == counted
    assert asked["needs"] == Decimal(11000)


@pytest.mark.parametrize(
    ("money", "held", "there"),
    [
        ("0", "10000", True),  # all of it set aside
        ("0", "9000", False),
        ("1000", "9000", True),
    ],
)
def test_d756_what_is_set_aside_for_the_period_counts(
    monkeypatch, money, held, there
) -> None:
    _no_order(monkeypatch)
    billed = SimpleNamespace(total_amount=_ngn("10000.00"))
    monkeypatch.setattr(
        charging, "_billed", stand_in(charging._billed, lambda *a: billed)
    )
    monkeypatch.setattr(
        charging,
        "_today_total",
        stand_in(charging._today_total, lambda *a: billed.total_amount.amount),
    )
    monkeypatch.setattr(charging, "GetFundingAvailabilityV1", lambda *a: None)
    monkeypatch.setattr(
        charging,
        "get_funding_availability",
        stand_in(charging.get_funding_availability, lambda *a, **k: None),
    )
    monkeypatch.setattr(
        charging,
        "free_money",
        stand_in(charging.free_money, lambda *a, **k: Decimal(money)),
    )
    said = charging.covers_again(
        None, TENANT, TENANT, "this", held={"this": Decimal(held)}
    )
    assert said is there


def test_d807_another_service_set_aside_at_a_lower_price_asks_nothing(
    monkeypatch,
) -> None:
    """This one needs 10,000 and it is free; the other cost 10,000 last time and
    its coming 8,000 is set aside: nothing is missing."""
    _no_order(monkeypatch)
    billed = SimpleNamespace(total_amount=_ngn("10000.00"))
    monkeypatch.setattr(
        charging, "_billed", stand_in(charging._billed, lambda *a: billed)
    )
    monkeypatch.setattr(
        charging,
        "_today_total",
        stand_in(charging._today_total, lambda *a: billed.total_amount.amount),
    )
    monkeypatch.setattr(charging, "GetFundingAvailabilityV1", lambda *a: None)
    monkeypatch.setattr(
        charging,
        "get_funding_availability",
        stand_in(charging.get_funding_availability, lambda *a, **k: None),
    )
    monkeypatch.setattr(
        charging,
        "free_money",
        stand_in(charging.free_money, lambda *a, **k: Decimal(10000)),
    )
    said = charging.covers_again(
        None,
        TENANT,
        TENANT,
        "this",
        beside=["other"],
        held={"other": Decimal(8000)},
    )
    assert said is True


def test_v9_the_paid_first_invoice_is_seen_behind_a_part_that_waits(
    monkeypatch,
) -> None:
    """20,000, of which 4,000 went back and waits: 16,000 is in."""
    contract = SimpleNamespace(
        id=TENANT,
        setup_price=Decimal(20000),
        setup_due=_at(4),
        setup_asked_again=["4000.00"],
    )
    states = {"setup": "paid", "setup.1": "waiting"}
    patch_charges(
        monkeypatch,
        "_setup_charge",
        lambda *a: SimpleNamespace(price=_ngn("20000.00")),
    )
    patch_charges(
        monkeypatch,
        "charge_state",
        lambda db, t, key: SimpleNamespace(state=states[key.source_fact_version]),
    )
    patch_charges(
        monkeypatch, "_went_back", lambda db, t, base, n: Decimal(0 if n else 4000)
    )
    patch_charges(monkeypatch, "_never_ran", lambda contract: True)
    ((key, share, left),) = charges.one_time_in(None, TENANT, contract)
    assert (key.source_fact_version, share, left) == (
        "setup",
        Decimal("0.8"),
        Decimal(16000),
    )
    assert charges.one_time_paid(None, TENANT, contract) is True


@pytest.mark.parametrize(("free", "there"), [("0", False), ("50", True)])
def test_d894_an_orders_money_does_not_count_for_the_other_service(
    monkeypatch, free, there
) -> None:
    """The order holds 100 and this service's line has 50 of it left: that pays
    for this one, never for the other, whose line has none."""
    billed = SimpleNamespace(total_amount=_ngn("50.00"))
    monkeypatch.setattr(
        charging, "_billed", stand_in(charging._billed, lambda *a: billed)
    )
    monkeypatch.setattr(
        charging,
        "_today_total",
        stand_in(charging._today_total, lambda *a: billed.total_amount.amount),
    )
    monkeypatch.setattr(charging, "GetFundingAvailabilityV1", lambda *a: None)
    monkeypatch.setattr(
        charging,
        "get_funding_availability",
        stand_in(charging.get_funding_availability, lambda *a, **k: None),
    )
    monkeypatch.setattr(
        charging,
        "_source",
        lambda key: SimpleNamespace(read=lambda *a: SimpleNamespace(sale_line=key)),
    )
    # the order's money is the share of this line alone (D-932)
    monkeypatch.setattr(
        charging,
        "order_held",
        stand_in(charging.order_held, lambda *a: ("order", Decimal(100))),
    )
    monkeypatch.setattr(
        charging,
        "own_money",
        lambda db, scope, account, line, had: Decimal(50 if line == "this" else 0),
    )
    monkeypatch.setattr(
        charging,
        "free_money",
        stand_in(charging.free_money, lambda *a, **k: Decimal(free)),
    )
    said = charging.covers_again(None, TENANT, TENANT, "this", beside=["other"])
    assert said is there
