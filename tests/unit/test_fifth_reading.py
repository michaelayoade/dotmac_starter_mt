"""The fifth money reading of 27 December.

Not run: testing is off."""

from __future__ import annotations

import uuid
from contextlib import nullcontext
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_money_flows import charging_switch, jobs, waiting_money
from dotmac_money_flows import funded_charge as flows
from dotmac_subscriptions import charges

from tests.subscription_charges import patch_charges

TENANT = uuid.uuid4()
NOW = datetime(2026, 12, 27, tzinfo=UTC)


@pytest.mark.parametrize(
    ("service_ref", "waits", "held"),
    [(None, True, True), (None, False, False), ("a service", True, False)],
)
def test_a_charge_that_keeps_no_service_on_waits_behind_one_that_does(
    monkeypatch, service_ref: str | None, waits: bool, held: bool
) -> None:
    monkeypatch.setattr(
        flows,
        "what_is_paid_first",
        stand_in(flows.what_is_paid_first, lambda *a, **k: "oldest"),
    )
    row = SimpleNamespace(
        service_ref=service_ref, charge_ref="x", billing_account_id=uuid.uuid4()
    )
    db = SimpleNamespace(scalar=lambda *a: waits)
    scope = SimpleNamespace(tenant_id=TENANT)
    assert flows._service_first(db, scope, row) is held


@pytest.mark.parametrize(("on", "said"), [(False, True), (True, False)])
def test_an_add_on_never_asked_is_on_while_charging_is_off(
    monkeypatch, on: bool, said: bool
) -> None:
    patch_charges(monkeypatch, "_setting", lambda *a: True)
    patch_charges(monkeypatch, "_asked", lambda *a: [])
    patch_charges(monkeypatch, "charging_since", lambda *a: NOW.date() if on else None)
    db = SimpleNamespace(get=lambda *a: None)
    assert charges.add_on_on(db, TENANT, uuid.uuid4(), uuid.uuid4(), NOW) is said


def test_switching_off_shows_what_still_waits() -> None:
    db = SimpleNamespace(
        execute=lambda *a: SimpleNamespace(all=lambda: [("NGN", 2, 1500)])
    )
    shown = charging_switch.would_wait(SimpleNamespace(db=db, tenant_id=TENANT))
    assert shown.rows == (("Paid by the next money", "2", "NGN 1,500.00"),)


def test_the_waiting_amount_is_asked_with_the_context(monkeypatch) -> None:
    """``_amount_at`` runs as written: it was called with the wrong arguments."""
    key = SimpleNamespace(
        source_system="s",
        source_kind="k",
        source_fact_id="f",
        source_fact_version="1",
    )
    pending = SimpleNamespace(charge_ref=flows.charge_ref_for(key), created_at=NOW)
    money = SimpleNamespace(amount=10, currency=SimpleNamespace(code="NGN"))
    rated = SimpleNamespace(
        due_at=NOW,
        total=money,
        period_starts_at=None,
        period_ends_at=None,
        period_fixed=False,
        key=key,
    )
    ports = SimpleNamespace(charges=SimpleNamespace(read=lambda *a, **k: rated))
    added: list = []
    db = SimpleNamespace(
        scalars=lambda *a: SimpleNamespace(all=lambda: [pending]),
        scalar=lambda *a: None,
        add=added.append,
        flush=lambda: None,
    )
    monkeypatch.setattr(waiting_money, "charge_ports", lambda: ports)
    monkeypatch.setattr(
        flows, "_read_policy", stand_in(flows._read_policy, lambda *a: None)
    )
    monkeypatch.setattr(
        flows,
        "what_is_paid_first",
        stand_in(flows.what_is_paid_first, lambda *a, **k: "oldest"),
    )
    monkeypatch.setattr(
        flows,
        "goodwill_for_waiting",
        stand_in(flows.goodwill_for_waiting, lambda *a: Decimal(0)),
    )
    monkeypatch.setattr(
        waiting_money,
        "_customer_of",
        stand_in(waiting_money._customer_of, lambda *a: None),
    )
    monkeypatch.setattr(
        waiting_money, "paid_ahead", stand_in(waiting_money.paid_ahead, lambda *a: None)
    )
    monkeypatch.setattr(
        waiting_money,
        "charge_of",
        stand_in(
            waiting_money.charge_of,
            lambda *a: SimpleNamespace(description="d", starts_at=None, ends_at=None),
        ),
    )
    assert waiting_money.refresh_account(db, TENANT, uuid.uuid4(), NOW) == 1
    assert added[0].amount == 10


def _run(monkeypatch, *, fails: bool, on: bool) -> tuple[list, object]:
    retried: list = []
    db = SimpleNamespace(scalars=lambda *a: [uuid.uuid4()])
    monkeypatch.setattr(jobs, "running_job", lambda: "job")
    monkeypatch.setattr(jobs, "job_time", lambda c: NOW)
    monkeypatch.setattr(
        jobs,
        "get_paid_time_changes",
        stand_in(jobs.get_paid_time_changes, lambda *a, **k: []),
    )
    monkeypatch.setattr(
        jobs, "refresh_account", stand_in(jobs.refresh_account, lambda *a: None)
    )
    monkeypatch.setattr(
        jobs, "refresh_short", stand_in(jobs.refresh_short, lambda *a: [])
    )
    monkeypatch.setattr(jobs, "charge_ports", lambda: None)
    monkeypatch.setattr(jobs, "company_day", lambda *a: NOW.date())
    monkeypatch.setattr(jobs, "may_charge", stand_in(jobs.may_charge, lambda *a: on))
    monkeypatch.setattr(
        jobs, "reaches_real_people", stand_in(jobs.reaches_real_people, lambda *a: None)
    )
    monkeypatch.setattr(jobs, "begun_with", stand_in(jobs.begun_with, lambda *a: None))
    monkeypatch.setattr(
        jobs, "still_charging", stand_in(jobs.still_charging, lambda *a: None)
    )
    monkeypatch.setattr(
        jobs.waiting,
        "waiting_ids",
        stand_in(jobs.waiting.waiting_ids, lambda *a: [uuid.uuid4()]),
    )
    monkeypatch.setattr(
        jobs.waiting,
        "retry",
        stand_in(jobs.waiting.retry, lambda *a, **k: retried.append(a[-1])),
    )
    monkeypatch.setattr(
        jobs,
        "on_account_credit_changed",
        stand_in(jobs.on_account_credit_changed, lambda *a, **k: None),
    )

    def terms(*a: object, **k: object) -> None:
        if fails:
            raise ValueError("broken")

    monkeypatch.setattr(
        jobs, "reevaluate_account_terms", stand_in(jobs.reevaluate_account_terms, terms)
    )
    sessions = SimpleNamespace(transaction=lambda: nullcontext(db))
    context = SimpleNamespace(tenant_id=TENANT)
    try:
        return retried, jobs.waiting_charges(sessions, None, context)
    except RuntimeError as error:
        return retried, error


@pytest.mark.parametrize(("on", "times"), [(True, 1), (False, 0)])
def test_the_daily_retry_asks_only_while_charging_is_on(
    monkeypatch, on: bool, times: int
) -> None:
    retried, _outcome = _run(monkeypatch, fails=False, on=on)
    assert len(retried) == times


def test_a_run_in_which_every_account_fails_has_failed(monkeypatch) -> None:
    _retried, outcome = _run(monkeypatch, fails=True, on=True)
    assert isinstance(outcome, RuntimeError)


def test_a_refused_charge_stops_only_itself(monkeypatch) -> None:
    keys = [
        SimpleNamespace(
            source_system="s",
            source_kind="k",
            source_fact_id=fact,
            source_fact_version="1",
        )
        for fact in ("refused", "good")
    ]
    pending = [
        SimpleNamespace(charge_ref=flows.charge_ref_for(key), created_at=NOW)
        for key in keys
    ]
    money = SimpleNamespace(amount=10, currency=SimpleNamespace(code="NGN"))

    def read(*a, key, **k):
        if key.source_fact_id == "refused":
            raise waiting_money.DocumentsRefused("total_differs", "changed")
        return SimpleNamespace(
            due_at=NOW,
            total=money,
            period_starts_at=None,
            period_ends_at=None,
            period_fixed=False,
            key=key,
        )

    ports = SimpleNamespace(charges=SimpleNamespace(read=read))
    added: list = []
    db = SimpleNamespace(
        scalars=lambda *a: SimpleNamespace(all=lambda: pending),
        scalar=lambda *a: None,
        add=added.append,
        flush=lambda: None,
    )
    monkeypatch.setattr(waiting_money, "charge_ports", lambda: ports)
    monkeypatch.setattr(
        flows, "_read_policy", stand_in(flows._read_policy, lambda *a: None)
    )
    monkeypatch.setattr(
        flows,
        "what_is_paid_first",
        stand_in(flows.what_is_paid_first, lambda *a, **k: "oldest"),
    )
    monkeypatch.setattr(
        flows,
        "goodwill_for_waiting",
        stand_in(flows.goodwill_for_waiting, lambda *a: Decimal(0)),
    )
    monkeypatch.setattr(
        waiting_money,
        "_customer_of",
        stand_in(waiting_money._customer_of, lambda *a: None),
    )
    monkeypatch.setattr(
        waiting_money, "paid_ahead", stand_in(waiting_money.paid_ahead, lambda *a: None)
    )
    monkeypatch.setattr(
        waiting_money,
        "charge_of",
        stand_in(
            waiting_money.charge_of,
            lambda *a: SimpleNamespace(description="d", starts_at=None, ends_at=None),
        ),
    )
    assert waiting_money.refresh_account(db, TENANT, uuid.uuid4(), NOW) == 1
    assert len(added) == 1


@pytest.mark.parametrize(("listed", "kept"), [(None, 1), ("changed", 0)])
def test_a_refusal_is_kept_in_charges_waiting_once(
    monkeypatch, listed: str | None, kept: int
) -> None:
    done: list = []
    monkeypatch.setattr(
        waiting_money.waiting,
        "reason_of",
        stand_in(waiting_money.waiting.reason_of, lambda *a: listed),
    )
    monkeypatch.setattr(
        waiting_money.waiting,
        "keep",
        stand_in(waiting_money.waiting.keep, lambda *a: done.append(a)),
    )
    monkeypatch.setattr(
        waiting_money,
        "account_first",
        stand_in(waiting_money.account_first, lambda *a: None),
    )
    error = waiting_money.DocumentsRefused("total_differs", "changed")
    error.said = "changed"
    waiting_money.say_why(None, TENANT, uuid.uuid4(), NOW, [("key", error)], [])
    assert len(done) == kept
