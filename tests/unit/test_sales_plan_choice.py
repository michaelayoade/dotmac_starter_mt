"""A visitor's choice of a plan makes an order by itself only where nothing
needs a person."""

from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID

import pytest
from dotmac_sales import coverage, definitions, handover, paid, plan_link

_T = UUID(int=1)


@pytest.mark.parametrize(
    ("customer", "shared", "served", "limit", "why"),
    [
        (None, False, None, 20000, "coverage_not_sure"),
        (None, False, coverage.YES, 20000, None),
        (UUID(int=5), False, coverage.YES, 20000, "customer_already"),
        (None, True, coverage.YES, 20000, "somebody_else_has_the_address"),
        (None, False, coverage.UNKNOWN, 20000, "coverage_not_sure"),
        (None, False, coverage.YES, 0, "above_the_limit"),
    ],
)
def test_what_goes_to_a_salesperson(
    monkeypatch: pytest.MonkeyPatch,
    customer: UUID | None,
    shared: bool,
    served: str | None,
    limit: int,
    why: str | None,
) -> None:
    monkeypatch.setattr(definitions, "_reached_elsewhere", lambda *a, **k: shared)
    monkeypatch.setattr(plan_link, "_place_says", lambda *a: served)
    monkeypatch.setattr(plan_link, "resolve", lambda *a, **k: limit)
    db = SimpleNamespace(scalar=lambda _q: customer)
    ctx = SimpleNamespace(tenant_id=_T, now=datetime.now(UTC))
    lead = SimpleNamespace(party_id=UUID(int=2))
    assert plan_link.needs_a_person(db, ctx, lead, Decimal("10750")) == why


@pytest.mark.parametrize(("vat", "shown"), [(Decimal("750"), 1), (None, 0)])
def test_a_plan_is_offered_with_its_vat_or_not_at_all(
    monkeypatch: pytest.MonkeyPatch, vat: Decimal | None, shown: int
) -> None:
    plan = handover.OfferedPlan("p", "Home", Decimal("10000"), "NGN", "a month")
    monkeypatch.setattr(definitions, "TAX_OF", [lambda *a: vat])
    monkeypatch.setattr(handover, "offered", lambda *a: [plan])
    monkeypatch.setattr(plan_link, "company_day", lambda *a: None)
    lead = SimpleNamespace(installation_place_id=None)
    found = plan_link.offers(None, _T, lead)
    assert len(found) == shown
    if found:
        assert found[0].label == "Home: NGN 10,750.00 a month, VAT 750.00 included"
        assert found[0].value == "p|NGN|10000|750"


def test_a_second_press_says_the_same_and_makes_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    enquiry = SimpleNamespace(choice_outcome="waiting")
    monkeypatch.setattr(plan_link, "_quote_of", lambda *a: pytest.fail("made again"))
    db = SimpleNamespace(scalar=lambda _q: enquiry)
    done = plan_link._choose(db, _T, UUID(int=3), {"plan": "p|NGN|10000|750"})
    assert done.message.default == "We have your order and are confirming it."


@pytest.mark.parametrize(
    ("total", "lines", "same"),
    [
        ("10750", [("p", "plan_version:v1")], True),
        ("11750", [("p", "plan_version:v1")], False),
        ("10750", [("p", "plan_version:v0")], False),
    ],
)
def test_only_what_was_seen_is_accepted(
    monkeypatch: pytest.MonkeyPatch,
    total: str,
    lines: list[tuple[str, str]],
    same: bool,
) -> None:
    seen = plan_link.Offer(
        "p|NGN|10000|750|v1",
        "Home",
        "p",
        "Home",
        "NGN",
        Decimal("10000"),
        Decimal("750"),
        "v1",
    )
    monkeypatch.setattr(plan_link, "offers", lambda *a: [seen])
    db = SimpleNamespace(execute=lambda _q: SimpleNamespace(all=lambda: lines))
    enquiry = SimpleNamespace(tenant_id=_T, choice_value=seen.value)
    quote = SimpleNamespace(id=UUID(int=4), total=Decimal(total), currency="NGN")
    assert plan_link._same_offer(db, enquiry, SimpleNamespace(), quote) is same
    gone = SimpleNamespace(tenant_id=_T, choice_value="p|NGN|9000|675|v0")
    assert not plan_link._same_offer(db, gone, SimpleNamespace(), quote)


def test_part_paid_first_hands_the_choice_to_a_person(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    order = SimpleNamespace(tenant_id=_T, customer_ref=_T, total=Decimal("10750"))
    db = SimpleNamespace(scalar=lambda _q: order)
    monkeypatch.setattr(paid, "CANNOT_BE_PAID", [])
    monkeypatch.setattr(paid, "required", lambda *a: Decimal("5375"))
    with pytest.raises(plan_link._Left, match="not_paid_in_advance"):
        plan_link._not_paid_first(db, UUID(int=4), datetime.now(UTC))


def test_an_order_of_a_choice_asks_the_whole_whatever_is_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    order = SimpleNamespace(
        tenant_id=_T,
        choice_unpaid_days=7,
        total=Decimal("10750"),
        lines=[],
    )
    monkeypatch.setattr(paid, "MONEY_HELD", [lambda *a: Decimal("0")])
    monkeypatch.setattr(paid, "PAYS_AFTERWARDS", [lambda *a: True])
    monkeypatch.setattr(paid, "resolve", lambda *a, **k: 0)
    assert paid.required(None, order) == Decimal("10750.00")


@pytest.mark.parametrize(
    ("order", "quote", "outcome", "words"),
    [
        ("waiting_payment", None, "ordered", "waits for your payment"),
        ("confirmed", None, "ordered", "is confirmed"),
        ("cancelled", None, "ordered", "has ended"),
        (None, "draft", "waiting", "are confirming it"),
        (None, "draft", "person", "are confirming it"),
        (None, "draft", "refused", "at the price you saw"),
        (None, "rejected", "person", "can't take this order"),
    ],
)
def test_the_link_shows_how_it_stands(
    order: str | None, quote: str | None, outcome: str, words: str
) -> None:
    answers = iter([order, quote])
    db = SimpleNamespace(scalar=lambda _q: next(answers))
    enquiry = SimpleNamespace(
        tenant_id=_T, choice_quote_id=UUID(int=4), choice_outcome=outcome
    )
    assert words in plan_link.stands(db, enquiry).default


def test_the_account_is_closed_only_the_set_days_after_the_order_ended(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    order = SimpleNamespace(
        number="SO-1",
        choice_account_id=UUID(int=9),
        choice_ended_seen_at=None,
        choice_account_looked_at=None,
    )
    sessions = SimpleNamespace(
        transaction=lambda: nullcontext(SimpleNamespace(scalar=lambda _q: order))
    )
    asked: list[object] = []
    monkeypatch.setattr(plan_link, "resolve", lambda *a, **k: 7)
    monkeypatch.setattr(
        plan_link, "close_unused", lambda *a, **k: asked.append(k) or ""
    )
    assert plan_link._close_empty(sessions, _T, UUID(int=4)) == ""
    order.choice_ended_seen_at = datetime.now(UTC) - timedelta(days=6)
    assert plan_link._close_empty(sessions, _T, UUID(int=4)) == ""
    assert not asked and order.choice_account_looked_at is None
    order.choice_ended_seen_at = datetime.now(UTC) - timedelta(days=8)
    assert plan_link._close_empty(sessions, _T, UUID(int=4)) == "closed"
    assert len(asked) == 1


def test_a_visitor_orders_nothing_while_the_road_is_shut(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The setting switched on opens nothing while something is not ready."""
    assert plan_link.NOT_READY
    monkeypatch.setattr(plan_link, "resolve", lambda *a, **k: True)
    monkeypatch.setattr(plan_link, "offers", lambda *a: pytest.fail("offered"))
    monkeypatch.setattr(plan_link, "_quote_of", lambda *a: pytest.fail("ordered"))
    enquiry = SimpleNamespace(tenant_id=_T, choice_outcome=None, email="a@example.com")
    db = SimpleNamespace(scalar=lambda _q: enquiry, get=lambda *a: enquiry)

    with pytest.raises(plan_link.LinkRefused):
        plan_link._choose(db, _T, UUID(int=3), {"plan": "p|NGN|10000|750"})

    assert plan_link._show(db, _T, UUID(int=3)) is None
    assert enquiry.choice_outcome is None
