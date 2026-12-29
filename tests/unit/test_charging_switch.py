"""Nothing is asked by itself while charging is off, or for before the day it
was switched on from. Payments and letting go go on.

Not run: testing is off."""

from __future__ import annotations

import importlib
import uuid
from contextlib import nullcontext
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_money_flows import charging_switch
from dotmac_subscriptions import jobs

# The package gives the function under the module's name; this is the module.
charging_on_module = importlib.import_module("dotmac_subscriptions.charging_on")

TENANT = uuid.uuid4()
NOW = datetime(2026, 12, 27, 9, tzinfo=UTC)


@pytest.mark.parametrize(
    ("from_day", "asked_for", "allowed"),
    [
        (None, date(2026, 12, 27), False),
        (date(2026, 12, 27), date(2026, 12, 26), False),
        (date(2026, 12, 27), date(2026, 12, 27), True),
    ],
)
def test_nothing_is_asked_off_or_before_the_day(
    monkeypatch, from_day: date | None, asked_for: date, allowed: bool
) -> None:
    monkeypatch.setattr(
        charging_switch,
        "charging_from",
        stand_in(charging_switch.charging_from, lambda *a: from_day),
    )
    assert charging_switch.may_charge(None, TENANT, asked_for) is allowed


def test_the_charge_run_ends_early_while_off(monkeypatch) -> None:
    monkeypatch.setattr(jobs, "running_job", lambda: "job")
    monkeypatch.setattr(
        jobs, "cancelled_lines", stand_in(jobs.cancelled_lines, lambda *a: [])
    )
    monkeypatch.setattr(jobs, "lines_left", stand_in(jobs.lines_left, lambda *a: []))
    monkeypatch.setattr(
        jobs, "contracts_waiting", stand_in(jobs.contracts_waiting, lambda *a: [])
    )
    monkeypatch.setattr(
        jobs,
        "due_to_start_elsewhere",
        stand_in(jobs.due_to_start_elsewhere, lambda *a: []),
    )
    monkeypatch.setattr(
        jobs, "charging_since", stand_in(jobs.charging_since, lambda *a: None)
    )
    monkeypatch.setattr(jobs, "begun_with", stand_in(jobs.begun_with, lambda *a: None))
    for name in ("changes_to_book", "_settle", "accounts_to_charge"):
        monkeypatch.setattr(jobs, name, lambda *a: pytest.fail("asked while off"))
    said: list[object] = []
    monkeypatch.setattr(jobs, "mark_charging_off", lambda db, t, now: said.append(t))
    sessions = SimpleNamespace(transaction=lambda: nullcontext(None))
    outcome = jobs.charge_run(sessions, None, SimpleNamespace(tenant_id=TENANT))
    assert outcome.detail == "charging_off"
    assert said == [TENANT]  # waiting services say why they wait


@pytest.mark.parametrize(
    ("outcome", "age", "said"),
    [
        ("ok", timedelta(hours=1), True),
        ("ok", timedelta(days=3), False),
        ("failed", timedelta(hours=1), False),
        ("skipped_paused", timedelta(hours=1), False),
    ],
)
def test_charging_is_on_only_after_both_runs_ended_well(
    monkeypatch, outcome: str, age: timedelta, said: bool
) -> None:
    from dotmac_durable_timers import jobs as timers

    monkeypatch.setattr(
        charging_on_module,
        "charging_from",
        stand_in(charging_on_module.charging_from, lambda *a: date(2026, 12, 1)),
    )
    monkeypatch.setattr(charging_on_module, "company_day", lambda *a: NOW.date())
    monkeypatch.setattr(
        timers,
        "get_state",
        lambda *a, **k: SimpleNamespace(
            paused=False, last_outcome=outcome, last_run_at=NOW - age
        ),
    )
    assert charging_on_module.charging_on(None, TENANT, NOW) is said
