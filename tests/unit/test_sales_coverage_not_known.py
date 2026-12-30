"""A company may hold a paid order when coverage is not known (D-1444)."""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from dotmac_sales import coverage, definitions, paid, service


def _order(place: object = "a place") -> Any:
    return SimpleNamespace(
        tenant_id=uuid4(),
        status="waiting_payment",
        customer_ref=uuid4(),
        lines=[],
        quote=SimpleNamespace(lead_id=uuid4() if place else None),
    )


def _db() -> Any:
    lead = SimpleNamespace(
        installation_place_id=uuid4(),
        installation_latitude=None,
        installation_longitude=None,
    )
    return SimpleNamespace(get=lambda *a: lead)


def _says(monkeypatch: pytest.MonkeyPatch, setting: bool, answer: str | None) -> None:
    monkeypatch.setattr(paid, "resolve", lambda *a, **k: setting)
    found = None if answer is None else coverage.CoverageAnswer(answer)
    monkeypatch.setattr(coverage, "ask", lambda *a: found)


def _paid(monkeypatch: pytest.MonkeyPatch, in_hand: str) -> None:
    """Billing is there, 100 is required, ``in_hand`` of it has arrived."""
    monkeypatch.setattr(paid, "MONEY_HELD", [lambda *a: Decimal(in_hand)])
    monkeypatch.setattr(paid, "in_hand", lambda *a: Decimal(in_hand))
    monkeypatch.setattr(paid, "required", lambda *a: Decimal("100"))


@pytest.mark.parametrize(
    ("setting", "answer", "place", "held"),
    [
        (False, coverage.UNKNOWN, "a place", False),
        (False, None, None, False),
        (True, coverage.UNKNOWN, "a place", True),
        (True, None, "a place", True),
        (True, coverage.YES, None, True),
        (True, coverage.YES, "a place", False),
    ],
)
def test_who_is_held(
    monkeypatch: pytest.MonkeyPatch,
    setting: bool,
    answer: str | None,
    place: object,
    held: bool,
) -> None:
    _says(monkeypatch, setting, answer)
    assert paid.coverage_unknown(_db(), _order(place)) is held


def test_an_answer_not_known_is_no_refusal_of_the_payment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _says(monkeypatch, True, coverage.UNKNOWN)
    assert paid.not_served(_db(), _order()) is False


@pytest.mark.parametrize(
    ("answer", "told"),
    [(coverage.NO, "not served"), (coverage.UNKNOWN, "not known")],
)
def test_held_lines_tell_a_person_in_the_right_words(
    monkeypatch: pytest.MonkeyPatch, answer: str, told: str
) -> None:
    said: list[str] = []
    _says(monkeypatch, True, answer)
    _paid(monkeypatch, "100")
    monkeypatch.setattr(paid, "NOT_SERVED_TOLD", [lambda *a: said.append("not served")])
    monkeypatch.setattr(paid, "NOT_KNOWN_TOLD", [lambda *a: said.append("not known")])
    assert paid._not_deliverable(_db(), _order()) is True
    assert said == [told]
    assert paid.waits_said(_db(), _order()) == (
        "A person: not sold at this place"
        if answer == coverage.NO
        else "A person: coverage not known"
    )


def test_an_unpaid_order_names_the_amount_and_a_paid_one_the_person(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _says(monkeypatch, True, coverage.UNKNOWN)
    monkeypatch.setattr(paid, "due_in_advance", lambda *a: Decimal("100"))
    monkeypatch.setattr(paid, "_percent", lambda *a: 100)
    monkeypatch.setattr(paid, "unknown", lambda *a: False)
    order = _order()
    order.currency = "NGN"
    _paid(monkeypatch, "40")
    assert paid.waits_said(_db(), order) == (
        "NGN 60.00 (100% of 100.00 due in advance, 40.00 received)"
    )
    _paid(monkeypatch, "100")
    assert paid.waits_said(_db(), order) == "A person: coverage not known"


def test_without_billing_a_held_order_still_names_the_person(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _says(monkeypatch, True, coverage.UNKNOWN)
    monkeypatch.setattr(paid, "MONEY_HELD", [])
    monkeypatch.setattr(paid, "in_hand", lambda *a: Decimal("0.00"))
    monkeypatch.setattr(paid, "required", lambda *a: Decimal("0.00"))
    assert paid.waits_said(_db(), _order()) == "A person: coverage not known"


@pytest.mark.parametrize(
    ("in_hand", "by_choice", "asked"),
    [("100", False, Decimal("100")), ("40", True, None)],
)
def test_only_who_has_not_paid_is_let_off_paying(
    monkeypatch: pytest.MonkeyPatch,
    in_hand: str,
    by_choice: bool,
    asked: Decimal | None,
) -> None:
    _says(monkeypatch, True, coverage.UNKNOWN)
    _paid(monkeypatch, in_hand)
    monkeypatch.setattr(service, "deliver", lambda *a, **k: None)
    monkeypatch.setattr(definitions, "_own", lambda *a: None)
    order = _order()
    order.quote_id, order.asked_amount = uuid4(), None
    db = _db()
    db.scalar, db.flush = lambda _q: order, lambda: None
    ctx: Any = SimpleNamespace(db=db, tenant_id=order.tenant_id, now=None)
    said = definitions._confirm_unpaid(
        ctx, uuid4(), "a business", {"despite_coverage": "we serve it"}
    )
    assert said == {"despite_coverage": "we serve it"}
    assert (order.status, order.unpaid_by_choice) == ("confirmed", by_choice)
    assert order.asked_amount == asked


@pytest.mark.parametrize(
    ("answer", "goes_on"),
    [(coverage.UNKNOWN, False), (coverage.NO, False), (coverage.YES, True)],
)
def test_coverage_is_overruled_only_for_a_known_customer(
    monkeypatch: pytest.MonkeyPatch, answer: str, goes_on: bool
) -> None:
    _says(monkeypatch, True, answer)
    _paid(monkeypatch, "100")
    monkeypatch.setattr(service, "deliver", lambda *a, **k: None)
    monkeypatch.setattr(definitions, "_own", lambda *a: None)
    order = _order()
    order.quote_id, order.asked_amount = uuid4(), None
    order.customer_ref = None
    db = _db()
    db.scalar, db.flush = lambda _q: order, lambda: None
    ctx: Any = SimpleNamespace(db=db, tenant_id=order.tenant_id, now=None)
    values = {"despite_coverage": "we serve it"}
    if goes_on:  # nothing to overrule: as before
        assert definitions._confirm_unpaid(ctx, uuid4(), "a business", values) is None
        assert order.status == "confirmed"
        return
    with pytest.raises(definitions.ActionRefused) as refused:
        definitions._confirm_unpaid(ctx, uuid4(), "a business", values)
    assert refused.value.word == definitions._WHO_FIRST
    assert order.status == "waiting_payment"


def _held(**said: Any) -> Any:
    order = _order()
    order.status, order.lines_pending, order.quote_id = "confirmed", True, uuid4()
    for name, value in said.items():
        setattr(order, name, value)
    return order


def _press(monkeypatch: pytest.MonkeyPatch, order: Any, why: str) -> list[Any]:
    """What was handed over and what was kept."""
    done: list[Any] = []
    monkeypatch.setattr(service, "deliver", lambda *a, **k: done.append(k))
    monkeypatch.setattr(definitions, "_own", lambda *a: None)
    monkeypatch.setattr(
        definitions, "write_audit_event", lambda *a, **k: done.append(k)
    )
    db = _db()
    db.scalar = lambda _q: order
    ctx: Any = SimpleNamespace(
        db=db, tenant_id=order.tenant_id, now=None, actor=SimpleNamespace(id=uuid4())
    )
    definitions._deliver_anyway(ctx, uuid4(), {"why": why})
    return done


def test_a_confirmed_order_held_for_coverage_is_let_go_with_a_reason(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """D-1844."""
    _says(monkeypatch, True, coverage.UNKNOWN)
    order = _held()
    assert paid.waits_said(_db(), order) == "A person: coverage not known"
    handed, kept = _press(monkeypatch, order, "surveyed by hand")
    assert handed["overruled"] is True
    assert kept["details"] == {"despite_coverage": "surveyed by hand"}
    assert kept["actor_id"]


@pytest.mark.parametrize(
    ("answer", "said", "why"),
    [
        (coverage.UNKNOWN, {"status": "waiting_payment"}, "why"),
        (coverage.UNKNOWN, {"lines_pending": False}, "why"),
        (coverage.UNKNOWN, {"customer_ref": None}, "why"),
        (coverage.UNKNOWN, {}, "  "),
        (coverage.YES, {}, "why"),  # nothing holds it
    ],
)
def test_nothing_else_is_let_go(
    monkeypatch: pytest.MonkeyPatch, answer: str, said: dict[str, Any], why: str
) -> None:
    _says(monkeypatch, True, answer)
    with pytest.raises(definitions.ActionRefused):
        _press(monkeypatch, _held(**said), why)
