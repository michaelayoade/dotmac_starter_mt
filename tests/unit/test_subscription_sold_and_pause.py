"""A sold plan line, and a pause the customer makes and lifts."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

from dotmac_subscriptions import actions, charges, sold
from dotmac_subscriptions.definitions import SUBSCRIPTION_STEPS
from dotmac_subscriptions.manifest import module
from dotmac_subscriptions.models import SubscriptionContract

NOW = datetime(2026, 3, 1, tzinfo=UTC)


def _record(causes: str | None) -> SimpleNamespace:
    return SimpleNamespace(causes=causes, paused_until=None, started_on=None)


def test_only_the_customers_own_pause_is_marked_as_theirs() -> None:
    staff = _record(None)
    actions._paused(None, staff, None, NOW)
    assert staff.causes == "staff"
    own = _record(None)
    marked = actions._OWN_PAUSE.set(True)
    try:
        actions._paused(None, own, None, NOW)
    finally:
        actions._OWN_PAUSE.reset(marked)
    assert own.causes == "holiday"


def test_resume_is_refused_while_anything_else_stops_the_service() -> None:
    assert actions._not_own_pause(None, _record("holiday")) is None
    for causes in ("staff", "holiday staff", "holiday invoice_overdue", None):
        assert actions._not_own_pause(None, _record(causes)), causes


def test_a_customer_is_never_offered_activate() -> None:
    offered = next(
        shown.actions
        for shown in SubscriptionContract.__kind__.shown
        if shown.audience == "customer"
    )
    assert set(offered) == {"pause", "resume", "ask_to_end", "withdraw_end"}
    assert {"activate", "resume"} <= {step.code for step in SUBSCRIPTION_STEPS}


def test_the_module_takes_sold_lines() -> None:
    assert [spec.event_type for spec in module.event_handlers] == [
        sold.LINE_SOLD,
        sold.LINE_CANCELLED,
        sold.ORDER_CANCELLED,
    ]


def test_a_line_that_does_not_run_on_starts_nothing() -> None:
    # nothing is read for it: no session is needed
    sold.start(None, None, {"line_kind": "installation", "customer_id": "x"})


def test_a_discount_is_taken_for_its_periods_and_no_more() -> None:
    always = SimpleNamespace(
        discount_amount=Decimal(5), discount_periods=None, discount_until=None
    )
    none = SimpleNamespace(
        discount_amount=Decimal(0), discount_periods=None, discount_until=None
    )
    assert charges._discounted(None, None, always, [], date(2026, 4, 1))
    assert not charges._discounted(None, None, none, [], date(2026, 4, 1))


def test_a_period_that_begins_on_the_last_day_still_takes_the_discount() -> None:
    line = SimpleNamespace(
        discount_amount=Decimal(5),
        discount_periods=None,
        discount_until=date(2026, 6, 1),
    )
    assert charges._discounted(None, None, line, [], date(2026, 6, 1))
    assert not charges._discounted(None, None, line, [], date(2026, 6, 2))


def test_a_pause_is_moved_once() -> None:
    record = SimpleNamespace(paused_on=None, causes="holiday")
    actions._pause_over(record, NOW)  # nothing to move, nothing is read
    assert record.paused_on is None


def test_sales_can_ask_whether_a_line_has_begun_and_have_it_let_go() -> None:
    assert callable(sold.LINE_WORK.started)
    assert callable(sold.LINE_WORK.let_go)


def test_a_period_that_cost_nothing_stands_as_a_paid_one() -> None:
    row = SimpleNamespace(free=True, starts_at=NOW, ends_at=NOW + timedelta(days=30))
    state = charges.line_state(None, None, row)
    assert (state.state, state.starts_at, state.ends_at) == (
        "paid",
        NOW,
        NOW + timedelta(days=30),
    )
