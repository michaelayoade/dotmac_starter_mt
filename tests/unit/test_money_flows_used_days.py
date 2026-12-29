"""Used days that can't be charged: listed with the amount, kept listed, charged
once they can be, and not stopped while they can."""

from __future__ import annotations

from contextlib import nullcontext
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_money_flows import charging, charging_switch, funded_charge, waiting
from dotmac_money_flows.invoice_setup import WaitingStatus

_WHEN = datetime(2027, 1, 10, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _company_days(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(charging, "company_day", lambda db, tenant, at: at.date())


def _change() -> SimpleNamespace:
    price = SimpleNamespace(
        is_positive=True,
        amount=Decimal("3200.00"),
        currency=SimpleNamespace(code="NGN"),
    )
    return SimpleNamespace(
        billing_account_id=uuid4(),
        used_unpaid=price,
        period_starts_at=_WHEN,
        recorded_at=_WHEN,
    )


def test_the_reason_names_the_amount_and_the_days(monkeypatch) -> None:
    kept = []
    monkeypatch.setattr(
        charging,
        "get_paid_time_changes",
        stand_in(charging.get_paid_time_changes, lambda *a, **k: [_change()]),
    )
    monkeypatch.setattr(
        waiting, "keep", stand_in(waiting.keep, lambda *a: kept.append(a[4]))
    )
    monkeypatch.setattr(
        charging, "charge_state", stand_in(charging.charge_state, lambda *a: "listed")
    )
    key = charging.used_days_key(uuid4())
    assert charging._list_used_days(None, uuid4(), key) == "listed"
    (said,) = kept
    assert said.said.startswith("NGN 3,200.00 for used days from 2027-01-10")
    assert waiting.UNPRICED in said.said


def _row(**more) -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid4(),
        tenant_id=uuid4(),
        billing_account_id=uuid4(),
        source_system="money_flows",
        source_kind="used_days",
        source_fact_id=str(uuid4()),
        source_fact_version="1",
        status=WaitingStatus.waiting,
        held=None,
        **more,
    )


@pytest.mark.parametrize("priced", [False, True])
def test_the_daily_try_lists_again_or_charges(monkeypatch, priced) -> None:
    row, done = _row(), []
    db = SimpleNamespace(
        get=lambda *a, **k: row, scalar=lambda *a: _WHEN, flush=lambda: None
    )
    monkeypatch.setattr(waiting, "running_job", lambda: uuid4())
    monkeypatch.setattr(
        charging,
        "lock_account",
        stand_in(charging.lock_account, lambda *a: nullcontext()),
    )
    monkeypatch.setattr(
        funded_charge, "try_paid", stand_in(funded_charge.try_paid, lambda *a: None)
    )
    monkeypatch.setattr(
        charging,
        "charge_of",
        stand_in(charging.charge_of, lambda *a: "charge" if priced else None),
    )
    monkeypatch.setattr(
        charging,
        "_list_used_days",
        stand_in(
            charging._list_used_days, lambda *a: done.append("listed") or "listed"
        ),
    )
    monkeypatch.setattr(
        charging,
        "ask_for_charges",
        stand_in(charging.ask_for_charges, lambda *a: done.append("charged")),
    )
    waiting.retry(db, row.tenant_id, row.id)
    assert done == ["charged" if priced else "listed"]


def test_stop_is_refused_while_the_days_can_be_charged(monkeypatch) -> None:
    row = _row(reason=f"NGN 1.00 for used days {waiting.UNPRICED}: ...")
    monkeypatch.setattr(waiting, "object_session", lambda record: object())
    monkeypatch.setattr(
        charging, "_billed", stand_in(charging._billed, lambda *a: None)
    )
    monkeypatch.setattr(
        charging, "charge_of", stand_in(charging.charge_of, lambda *a: "charge")
    )
    with pytest.raises(ConflictError, match="Try again"):
        waiting._not_invoiced(None, row, None, _WHEN)


def test_a_failed_charge_of_used_days_keeps_the_cause() -> None:
    row = _row(reason=f"NGN 1.00 for used days {waiting.UNPRICED}: ...")
    db = SimpleNamespace(get=lambda *a, **k: row, flush=lambda: None)
    waiting.failed(db, row.tenant_id, row.id, "terms_missing")
    assert "terms_missing" in row.reason
    assert "NGN 1.00 for used days" in row.reason
    assert waiting.UNPRICED not in row.reason


class _Refusal(Exception):
    """Stands for a refusal that carries a code."""

    code: str


def _refused(code):
    error = _Refusal("refused")
    error.code = code
    return error


def test_a_refused_try_again_with_nowhere_to_say_it_fails(monkeypatch) -> None:
    refusal = _refused("terms_missing")

    def retry(db, tenant_id, waiting_id):
        raise refusal

    monkeypatch.setattr(waiting, "retry", retry)
    monkeypatch.setattr(waiting, "failed", stand_in(waiting.failed, lambda *a: False))
    monkeypatch.setattr(
        charging_switch,
        "reaches_real_people",
        stand_in(charging_switch.reaches_real_people, lambda *a: None),
    )
    db = SimpleNamespace(begin_nested=nullcontext)
    args = SimpleNamespace(waiting_id=uuid4())
    with pytest.raises(_Refusal, match="refused"):
        waiting.retry_charge(db, args, SimpleNamespace(tenant_id=uuid4()))


def test_something_changed_in_between_is_not_a_refusal() -> None:
    assert waiting.refusal_code(_refused("conflict")) is None
    assert waiting.refusal_code(_refused("terms_missing")) == "terms_missing"


def test_try_again_asks_nothing_where_it_would_reach_real_people(monkeypatch) -> None:
    monkeypatch.setattr(
        charging_switch,
        "reaches_real_people",
        stand_in(charging_switch.reaches_real_people, lambda *a: "live"),
    )
    monkeypatch.setattr(
        waiting, "retry", stand_in(waiting.retry, lambda *a: pytest.fail("asked"))
    )
    args = SimpleNamespace(waiting_id=uuid4())
    waiting.retry_charge(None, args, SimpleNamespace(tenant_id=uuid4()))
