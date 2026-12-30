"""The line before a renewal says nothing while its link is switched off."""

from datetime import date
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_services import ports
from dotmac_subscriptions.plan_change import _with_idle
from dotmac_subscriptions.portal_add_ons import _idle, _still_agreed


def test_nothing_is_said_while_switched_off(monkeypatch) -> None:
    monkeypatch.setattr(ports, "link_on", lambda *a: False)
    assert ports.renewal_said(None, uuid4(), uuid4()) == ""


def test_an_add_on_keeps_its_price_and_never_an_earlier_day() -> None:
    agreed = "Static: NGN 5 each period, without tax, from 01 January 2027."
    later = agreed.replace("01 January", "02 January")
    today = date(2027, 1, 2)
    assert _still_agreed(later, agreed, today)
    assert not _still_agreed(later, agreed, date(2027, 1, 1))
    assert not _still_agreed(agreed, later, today)
    assert not _still_agreed(later.replace("NGN 5", "NGN 6"), agreed, today)


def test_amounts_are_said_only_where_asked_for(monkeypatch) -> None:
    monkeypatch.setattr(ports, "link_on", lambda *a: True)
    monkeypatch.setattr(
        ports,
        "_partner",
        lambda point: lambda db, tenant, sub, now, *, amounts: str(amounts),
    )
    assert ports.renewal_said(None, uuid4(), uuid4()) == "False"
    assert ports.renewal_said(None, uuid4(), uuid4(), amounts=True) == "True"


def test_an_earlier_renewal_is_taken_from_the_balance_first(monkeypatch) -> None:
    from decimal import Decimal
    from types import SimpleNamespace

    from dotmac_kernel.money import Money, currency
    from dotmac_subscriptions import renewal_reads

    def money(value: int) -> Money:
        return Money.of(value, currency("NGN"))

    def item(name, day):
        return renewal_reads.Item(name, date(2027, 1, day), Decimal(10000), True)

    played = renewal_reads.Ahead(money(8000), (item("a", 1), item("b", 2)), frozenset())
    monkeypatch.setattr(
        renewal_reads,
        "price_of",
        stand_in(renewal_reads.price_of, lambda *a: money(10000)),
    )
    monkeypatch.setattr(
        renewal_reads, "ahead", stand_in(renewal_reads.ahead, lambda *a: played)
    )
    monkeypatch.setattr(renewal_reads, "company_day", lambda *a: date(2027, 1, 1))
    for name, short in (("a", 2000), ("b", 12000)):
        contract = SimpleNamespace(id=name, billing_account_id=uuid4())
        found = (date(2027, 1, 2), [])
        worked = renewal_reads.still_missing(None, None, contract, found)
        # money added pays the earlier one first: both have to fit
        assert worked[2:] == (Decimal(0), money(short))


def test_a_renewal_day_that_is_past_reads_as_waiting(monkeypatch) -> None:
    from datetime import UTC, datetime
    from types import SimpleNamespace

    from dotmac_kernel.money import Money, currency
    from dotmac_subscriptions import renewal_line, renewal_reads

    contract = SimpleNamespace(
        id="a",
        tenant_id="t",
        status="active",
        billing_account_id=uuid4(),
        planned_step=None,
    )
    db = SimpleNamespace(get=lambda *a: contract)
    short = Money.of(10000, currency("NGN"))
    monkeypatch.setattr(
        renewal_line,
        "needs_period",
        stand_in(renewal_line.needs_period, lambda *a: False),
    )
    monkeypatch.setattr(
        renewal_line,
        "next_taken",
        stand_in(renewal_line.next_taken, lambda *a: (date(2027, 2, 1), [])),
    )
    monkeypatch.setattr(renewal_line, "company_day", lambda *a: date(2027, 2, 18))
    asked = []

    def missing(_db, _tenant, _contract, found):
        asked.append(found[0])
        return short, short, None, short

    monkeypatch.setattr(renewal_line, "still_missing", missing)
    said = renewal_line.renewal(db, "t", "a", datetime.now(UTC), amounts=True)
    assert said == (
        "Your renewal is waiting for money: add NGN 10,000.00 to your account."
    )
    assert asked == [renewal_reads.NOW]


@pytest.mark.parametrize(
    ("idle", "said"),
    [
        ([], "Words."),
        (["A"], "Words. No more speed from: A."),
        (["A", "B", "C", "D"], "Words. No more speed from: A, B and 2 more."),
    ],
)
def test_the_extras_that_give_nothing_are_named_last(idle, said) -> None:
    assert _with_idle("Words.", idle) == said


@pytest.mark.parametrize(("down", "idle"), [(10_000, True), (90_000, False)])
def test_the_portal_leaves_out_an_extra_that_gives_no_speed(down, idle) -> None:
    speeds = {
        "down_kbps": None,
        "up_kbps": None,
        "committed_down_kbps": None,
        "committed_up_kbps": None,
    }
    own = SimpleNamespace(**{**speeds, "down_kbps": 50_000})
    extra = SimpleNamespace(**{**speeds, "down_kbps": down})
    db = SimpleNamespace(get=lambda *a: extra)
    price = SimpleNamespace(offer_version_id=1)
    assert _idle(db, price, own) is idle
