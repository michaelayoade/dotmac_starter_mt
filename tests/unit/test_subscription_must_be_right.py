"""What Subscriptions must do, from the definitions: statuses and actions, their
rights, and which money is asked (DOCTYPE-FIELDS-2, plan and subscription).

Not run: testing is off."""

from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_subscriptions import charges, plan_change
from dotmac_subscriptions.cadence import (
    BillingCadence,
    CadenceAlignment,
    CollectionTiming,
    EndOfMonthRule,
    IntervalUnit,
    ProrationPolicy,
    RateBasis,
)
from dotmac_subscriptions.definitions import PLAN_PRICE
from dotmac_subscriptions.manifest import module  # declares the definitions
from dotmac_subscriptions.models import SubscriptionContract
from dotmac_subscriptions.pages import PLAN, PLAN_VERSION, SUBSCRIPTION
from dotmac_subscriptions.settings import PREPAID_WARN_DAYS
from dotmac_subscriptions.statuses import (
    ENDED,
    POSTPAID_CHARGED,
    PREPAID_CHARGED,
)
from dotmac_subscriptions.stop_warnings import PREPAID_ENDS
from dotmac_subscriptions.with_notices import module_with_notices

from tests.subscription_charges import patch_charges

_STEPS = {s.code: s for s in SubscriptionContract.__kind__.lifecycle.actions}
_PLAN = "subscriptions.plan.write"
_SUBSCRIPTION = "subscriptions.subscription."


def _at(month: int, day: int = 1) -> datetime:
    return datetime(2026, month, day, tzinfo=UTC)


# -- statuses and actions ---------------------------------------------------


def test_ended_is_final() -> None:
    for step in _STEPS.values():
        if set(step.from_states) & set(ENDED):
            assert step.to in ENDED, step.code


def test_no_page_makes_a_service_stopped_or_hidden() -> None:
    assert not {s.to for s in _STEPS.values()} & {"stopped", "hidden"}


def test_only_active_or_suspended_ends_by_itself() -> None:
    step = _STEPS["expire"]
    assert set(step.from_states) == {"active", "suspended"}
    assert step.to == "expired"


@pytest.mark.parametrize(
    ("code", "right"),
    [
        ("activate", "activate"),
        ("suspend", "suspend"),
        ("end", "cancel"),
        ("expire", "cancel"),
        ("pause", "write"),
    ],
)
def test_each_step_asks_its_own_right(code: str, right: str) -> None:
    assert _STEPS[code].right == _SUBSCRIPTION + right


def test_taking_a_reason_and_a_pause_its_last_day() -> None:
    assert _STEPS["end"].reason and _STEPS["suspend"].reason
    assert not _STEPS["activate"].reason
    assert _STEPS["pause"].sets == ("paused_until",)


def _spec(resource, code: str):
    return next(a for a in resource.kind.declared.spec.actions if a.code == code)


def test_an_agreed_price_needs_both_rights() -> None:
    held = _spec(SUBSCRIPTION, "agree_price").permission
    assert set(held) == {_SUBSCRIPTION + "write", PLAN_PRICE}


def test_taking_over_asks_its_own_right() -> None:
    held = _spec(SUBSCRIPTION, "take_over").permission
    assert held == _SUBSCRIPTION + "take_over"


# -- which money is asked ---------------------------------------------------


def test_the_statuses_that_are_invoiced() -> None:
    # Cut off for non-payment: no new invoice. Paused, stopped, disabled: none.
    assert set(POSTPAID_CHARGED) == {"waiting", "active"}
    # A blocked prepaid service still renews; a waiting one is not invoiced.
    assert set(PREPAID_CHARGED) == {"active", "blocked"}


def _monthly(timing: CollectionTiming) -> BillingCadence:
    return BillingCadence(
        rate_basis=RateBasis.fixed_per_service_period,
        rate_unit=IntervalUnit.month,
        rate_quantity=Decimal(1),
        service_interval_unit=IntervalUnit.month,
        service_interval_count=1,
        invoice_interval_unit=IntervalUnit.month,
        invoice_interval_count=1,
        collection_timing=timing,
        alignment=CadenceAlignment.contract_anniversary,
        timezone_name="UTC",
        end_of_month_rule=EndOfMonthRule.clamp_to_month_end,
        proration_policy=ProrationPolicy.actual_calendar_days,
    )


def _next(
    monkeypatch,
    *,
    ends=None,
    history=(),
    withdrawn=False,
    paid=None,
    timing=CollectionTiming.arrears,
    as_of=None,
    oldest=None,
):
    patch_charges(monkeypatch, "_cadence_from", lambda _v: _monthly(timing))
    version = SimpleNamespace(id=uuid4(), starts_at=_at(1), ends_at=ends)
    rows = [
        SimpleNamespace(contract_version_id=version.id, period_index=i) for i in history
    ]
    return charges._next_postpaid(
        [version], rows, withdrawn, as_of or _at(12), oldest or _at(1), paid
    )


def test_after_use_is_due_at_the_end_of_the_period(monkeypatch) -> None:
    assert _next(monkeypatch, as_of=_at(1, 31)) is None
    _, index, starts, ends, due, skipped = _next(monkeypatch)
    assert (index, starts, ends, due) == (0, _at(1), _at(2), _at(2))
    assert not skipped


def test_an_ended_service_is_billed_up_to_its_end(monkeypatch) -> None:
    found = _next(monkeypatch, ends=_at(2, 10), history=(0,))
    assert found is not None
    assert (found[2], found[3], found[4]) == (_at(2), _at(2, 10), _at(2, 10))


def test_nothing_after_the_end(monkeypatch) -> None:
    assert _next(monkeypatch, ends=_at(2, 10), history=(0, 1)) is None


def test_a_period_is_asked_once_unless_it_was_withdrawn(monkeypatch) -> None:
    assert _next(monkeypatch, history=(0,))[1] == 1
    assert _next(monkeypatch, history=(0,), withdrawn=True)[1] == 0


def test_days_already_paid_ahead_are_not_billed_again(monkeypatch) -> None:
    assert _next(monkeypatch, paid=_at(3))[1] == 2


def test_older_than_the_lookback_is_listed_not_billed(monkeypatch) -> None:
    found = _next(monkeypatch, oldest=_at(3, 15))
    assert found is not None and found[1] == 2 and found[5]


def test_the_list_says_why_nothing_was_charged() -> None:
    assert {r.value for r in charges.NotCharged} == {
        "no_billing_account",
        "no_account_terms",
        "no_vat_category",
        "period_too_old",
        "waiting_for_money",
        "needs_a_look",
        "waits_for_start",
    }


def test_the_app_is_not_ready_without_the_contract_ports() -> None:
    assert [c.name for c in module.readiness_checks] == ["subscriptions.contract_ports"]


def test_setting_a_price_asks_the_price_right() -> None:
    assert PLAN_PRICE in _spec(PLAN, "put_on_sale").permission
    assert _PLAN in _spec(PLAN, "put_on_sale").permission
    assert _spec(PLAN_VERSION, "stop_selling").permission == _PLAN


def test_taking_over_is_shown_only_with_its_setting() -> None:
    assert _spec(SUBSCRIPTION, "take_over").when is not None


def test_the_warning_is_checked_before_it_is_sent() -> None:
    assert PREPAID_ENDS.must_check and PREPAID_ENDS.warns_of_stop
    assert PREPAID_ENDS.still_valid is not None
    assert PREPAID_WARN_DAYS.default == 3


def test_only_an_app_with_notices_gets_the_warning() -> None:
    assert "template_studio" not in module.tenant_dependencies
    assert "warn_prepaid" not in {job.code for job in module.jobs}
    assert "warn_prepaid" in {job.code for job in module_with_notices.jobs}


def test_crediting_unused_days_is_billings_right() -> None:
    jobs = {job.code: job.permissions for job in module.jobs}
    assert jobs["credit_unused_days"] == ("billing.invoice.credit",)


def test_the_last_part_of_an_ended_service_is_asked_however_old(monkeypatch) -> None:
    """Ended on 11 January; an earlier month held it up past the lookback."""
    patch_charges(
        monkeypatch, "_cadence_from", lambda _v: _monthly(CollectionTiming.arrears)
    )
    version = SimpleNamespace(id=uuid4(), starts_at=_at(1), ends_at=_at(1, 11))
    args = ([version], [], False, _at(6), _at(5), None)
    assert charges._next_postpaid(*args, stops=_at(1, 11)) is None
    found = charges._next_postpaid(*args, stops=_at(1, 11), keep_end=True)
    assert found is not None and (found[2], found[3]) == (_at(1), _at(1, 11))


def test_a_discount_in_percent_is_worked_out_again_at_a_new_price() -> None:
    line = SimpleNamespace(
        discount_periods=None,
        discount_percent=Decimal(10),
        discount_amount=Decimal(1000),
        discount_until=None,
        quantity=Decimal(1),
    )
    unit = SimpleNamespace(amount=Decimal(16000), scale=2)
    assert plan_change._carried(line, unit, date(2026, 4, 1)) == Decimal("1600.00")
    # one that has ended stays behind
    line.discount_until = date(2026, 3, 31)
    assert plan_change._carried(line, unit, date(2026, 4, 1)) == Decimal(0)


def test_terms_written_for_later_bill_nothing_past_the_end(monkeypatch) -> None:
    """New terms from 1 February; the service ended on 11 January."""
    patch_charges(
        monkeypatch, "_cadence_from", lambda _v: _monthly(CollectionTiming.arrears)
    )
    old = SimpleNamespace(id=uuid4(), starts_at=_at(1), ends_at=_at(2))
    found = charges._next_postpaid(
        [old], [], False, _at(3), _at(1), None, stops=_at(1, 11)
    )
    assert found is not None and found[3] == _at(1, 11)


def test_a_period_too_old_is_said_also_where_nothing_newer_is(monkeypatch) -> None:
    patch_charges(
        monkeypatch, "_cadence_from", lambda _v: _monthly(CollectionTiming.arrears)
    )
    version = SimpleNamespace(id=uuid4(), starts_at=_at(1), ends_at=_at(2))
    left: list = []
    args = ([version], [], False, _at(6), _at(5), None)
    assert charges._next_postpaid(*args, too_old=left) is None
    assert left == [(_at(1), _at(2))]
