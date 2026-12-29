"""Money that went back, with the sixth money reading's amounts (S1 to S8)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest
from dotmac_billing import money_back
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.money import Money, currency
from dotmac_subscriptions import charges

from tests.subscription_charges import patch_charges

TENANT = uuid.uuid4()
NGN = currency("NGN")


def _at(month: int, day: int = 1, hour: int = 0) -> datetime:
    return datetime(2026, month, day, hour, tzinfo=UTC)


def _part(amount: str) -> SimpleNamespace:
    return SimpleNamespace(amount=Decimal(amount))


@pytest.fixture(autouse=True)
def _utc_days(monkeypatch) -> None:
    patch_charges(monkeypatch, "company_day", lambda db, t, moment: moment.date())


@pytest.mark.parametrize("version", ["setup", "setup.1", "0", "0.1"])
def test_s1_s2_a_one_time_price_and_a_difference_have_no_used_days(version) -> None:
    key = charges.RatedChargeKeyV1(
        charges.SOURCE_SYSTEM, charges.SOURCE_KIND, str(TENANT), version
    )
    assert charges.in_use_from(None, TENANT, key) is None


def test_s1_twenty_thousand_bounced_after_nine_days_leaves_no_used_days() -> None:
    _, unpaid = money_back.paid_time(
        total=Decimal(20000),
        still_paid=Decimal(0),
        starts_at=_at(4),
        ends_at=_at(5),
        at=_at(4, 10),
        zone="UTC",
        minor_units=2,
        in_use_from=money_back.NEVER_IN_USE,
    )
    assert unpaid == 0


def test_s3_an_earlier_part_that_waits_stays_beside_the_later_one() -> None:
    base = charges.ChargeV1(
        key=charges._setup_key(TENANT),
        billing_account_id=TENANT,
        kind="one_off",
        description="One-time",
        price=Money.of(Decimal("10000.00"), NGN),
        price_includes_tax=True,
        tax_category="standard",
        due_at=_at(4),
        starts_at=None,
        ends_at=None,
        service_ref=None,
        contract_line_ref=str(TENANT),
        contract_version="1",
        price_version_id=str(TENANT),
    )
    asked = ["4000.00", "6000.00"]
    assert [charges._version_of(base, asked, n).price.amount for n in (1, 2)] == [
        Decimal("4000.00"),
        Decimal("6000.00"),
    ]
    assert charges._version_of(base, asked, 0) is None


def test_s2_s6_a_difference_keeps_the_days_it_was_for(monkeypatch) -> None:
    """3,000 was for the last 15 of 30 days: a whole period stands for 6,000, so
    ten days left are 2,000 of it, not 1,000."""
    change = SimpleNamespace(period_starts_at=_at(4), period_ends_at=_at(5))
    patch_charges(monkeypatch, "_went_back", lambda db, t, base, n: Decimal(3000))
    patch_charges(monkeypatch, "_cut_span", lambda *a: (_at(4, 16), _at(5), _at(5)))
    base = SimpleNamespace(price=Money.of(Decimal("3000.00"), NGN))
    owed, span = charges._part_asked(None, TENANT, None, change, base, [])
    assert owed == Decimal("3000.00")
    assert span is not None and Decimal(span[0]) == Decimal(6000)
    assert span[1:] == [_at(4, 16).isoformat(), _at(5).isoformat()]


def test_s2_only_the_days_up_to_where_the_period_under_it_bounced(monkeypatch) -> None:
    change = SimpleNamespace(period_starts_at=_at(4), period_ends_at=_at(5))
    patch_charges(monkeypatch, "_went_back", lambda db, t, base, n: Decimal(3000))
    patch_charges(monkeypatch, "_cut_span", lambda *a: (_at(4, 16), _at(5), _at(4, 21)))
    base = SimpleNamespace(price=Money.of(Decimal("3000.00"), NGN))
    owed, _span = charges._part_asked(None, TENANT, None, change, base, [])
    assert owed == Decimal("1000.00")  # 5 of the 15 days


def test_v3_only_the_first_invoices_part_is_cut(monkeypatch) -> None:
    """3,000 went back and 1,000 was asked; that 1,000 bounces: 1,000, not 333."""
    change = SimpleNamespace(period_starts_at=_at(4), period_ends_at=_at(5))
    gone = {0: Decimal(3000), 1: Decimal(1000)}
    patch_charges(monkeypatch, "_went_back", lambda db, t, base, n: gone[n])
    patch_charges(monkeypatch, "_cut_span", lambda *a: (_at(4, 16), _at(5), _at(4, 21)))
    base = SimpleNamespace(price=Money.of(Decimal("3000.00"), NGN))
    owed, _span = charges._part_asked(None, TENANT, None, change, base, ["1000.00"])
    assert owed == Decimal("1000.00")


@pytest.mark.parametrize(
    ("days", "handed", "now", "waits"),
    [
        (0, None, _at(4, 2), True),  # not handed over: no stop
        (0, _at(4, 1, 12), _at(4, 2, 11), True),  # under 24 hours
        (0, _at(4, 1, 12), _at(4, 2, 12), False),
        (3, _at(4, 1, 12), _at(4, 4, 11), True),
        (3, _at(4, 1, 12), _at(4, 4, 12), False),
    ],
)
def test_s4_s5_stops_full_days_after_the_customer_was_told(
    monkeypatch, days, handed, now, waits
) -> None:
    """One of two payments bounced: nothing was credited in full."""
    patch_charges(monkeypatch, "stops_apply", lambda *a: True)
    patch_charges(monkeypatch, "_setting", lambda *a: days)
    patch_charges(monkeypatch, "money_is_there", lambda *a: False)
    patch_charges(monkeypatch, "_row_key", lambda row: None)
    patch_charges(monkeypatch, "_BOUNCE_WARNING", [lambda *a: handed])
    contract = SimpleNamespace(billing_account_id=TENANT)
    row = SimpleNamespace(moved_days=0, bounce_stop_on=None, bounce_told_at=None)
    state = SimpleNamespace(bounced_at=_at(4), ends_at=_at(3, 25))
    assert (
        charges._before_the_stop(None, TENANT, contract, row, state, now, True) is waits
    )


@pytest.mark.parametrize(
    ("asked", "states", "missing"),
    [
        ([], [("paid", None)], False),
        ([], [("paid", "4000")], True),  # a part went back, not asked yet
        (["4000"], [("paid", "4000"), ("waiting", None)], True),
        # the newest part is paid while an older one still waits
        (["4000", "6000"], [("taken_back", "10000"), ("waiting", None)], True),
        (["4000"], [("paid", "4000"), ("paid", None)], False),
    ],
)
def test_s7_installation_looks_at_every_version(
    monkeypatch, asked, states, missing
) -> None:
    found = [
        SimpleNamespace(state=state, went_back=None if back is None else _part(back))
        for state, back in states
    ]
    found += [SimpleNamespace(state="paid", went_back=None)]
    patch_charges(
        monkeypatch,
        "charge_state",
        lambda db, t, key: found[int(key.source_fact_version.partition(".")[2] or 0)],
    )
    patch_charges(
        monkeypatch,
        "_setup_charge",
        lambda *a: SimpleNamespace(
            price_includes_tax=True, key=charges._setup_key(TENANT)
        ),
    )
    contract = SimpleNamespace(id=TENANT, setup_asked_again=asked, setup_let_go=False)
    assert charges._setup_missing(None, TENANT, contract) is missing


@pytest.mark.parametrize("again", [True, False])
def test_s8_a_voided_one_time_price_is_asked_again_or_let_go(
    monkeypatch, again
) -> None:
    contract = SimpleNamespace(setup_asked_again=[], setup_let_go=False)
    db = SimpleNamespace(
        scalars=lambda *a: SimpleNamespace(one_or_none=lambda: contract),
        flush=lambda: None,
    )
    patch_charges(
        monkeypatch,
        "charge_state",
        lambda *a: SimpleNamespace(invoice_id=uuid.uuid4(), went_back=None),
    )
    patch_charges(
        monkeypatch,
        "_setup_charge",
        lambda *a: SimpleNamespace(price_includes_tax=True, price=_part("20000.00")),
    )
    key = charges._setup_key(TENANT)
    assert charges.answer_voided(db, TENANT, key, again, None, "wrong") is True
    assert contract.setup_asked_again == (["v0:20000.00"] if again else [])
    assert contract.setup_let_go is not again


def test_a_handed_over_services_price_isnt_promised_to_a_run(monkeypatch) -> None:
    """D-1143: no run here asks for it, so "bill again" is refused."""
    contract = SimpleNamespace(
        setup_asked_again=[], setup_let_go=False, charged_elsewhere=True
    )
    db = SimpleNamespace(
        scalars=lambda *a: SimpleNamespace(one_or_none=lambda: contract)
    )
    key = charges._setup_key(TENANT)
    with pytest.raises(ConflictError, match="Another system charges"):
        charges.answer_voided(db, TENANT, key, True, None, "wrong")
    assert contract.setup_asked_again == []


@pytest.mark.parametrize(
    ("n", "ended", "amount"),
    [
        (0, _at(4, 21), "1000.00"),  # changed on the 16th, ended on the 21st
        (1, _at(4, 21), "1000.00"),  # 3,000 for 15 days, 5 of them used
        (1, _at(5, 3), "3000.00"),
        (1, _at(4, 16), None),
    ],
)
def test_a_waiting_difference_of_an_ended_service_is_what_was_used(
    monkeypatch, n, ended, amount
) -> None:
    patch_charges(
        monkeypatch, "_cut_to", lambda db, t, contract, change, ends: min(ends, ended)
    )
    charge = charges.ChargeV1(
        key=charges._key(TENANT, 0, n),
        billing_account_id=TENANT,
        kind="service",
        description="Difference",
        # version 0 carries a whole period's difference
        price=Money.of(Decimal("6000.00" if not n else "3000.00"), NGN),
        price_includes_tax=True,
        tax_category="standard",
        due_at=_at(4, 16),
        starts_at=_at(4) if not n else _at(4, 16),
        ends_at=_at(5),
        service_ref=None,
        contract_line_ref=str(TENANT),
        contract_version="1",
        price_version_id=str(TENANT),
    )
    contract = SimpleNamespace()
    change = SimpleNamespace(changed_at=_at(4, 16))
    found = charges._used_only(None, TENANT, contract, change, charge, n)
    assert (None if found is None else str(found.price.amount)) == amount
