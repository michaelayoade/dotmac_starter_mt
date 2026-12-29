"""Paid or billed is one fact, started another: a plan that starts when
installed is not started by charging, and no day of it runs before that."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_subscriptions import charges, sold

from tests.subscription_charges import patch_charges

ORDERED = datetime(2026, 4, 1, 9, tzinfo=UTC)
INSTALLED = datetime(2026, 4, 11, 15, tzinfo=UTC)


def _contract(rule: str | None) -> SimpleNamespace:
    return SimpleNamespace(
        tenant_id=uuid.uuid4(),
        id=uuid.uuid4(),
        started_on=None,
        count_rule=rule,
        setup_price=None,
        setup_due=None,
        counts_from=None,
    )


def _row(**values: object) -> SimpleNamespace:
    held = {"period_index": None, "moved_days": 0, "starts_at": None}
    return SimpleNamespace(**{**held, **values})


def test_periods_count_from_the_day_kept_on_the_subscription() -> None:
    version = SimpleNamespace(starts_at=ORDERED)
    kept = SimpleNamespace(counts_from=INSTALLED)
    assert charges.counting_start(kept, version) == INSTALLED
    none = SimpleNamespace(counts_from=None)
    assert charges.counting_start(none, version) == ORDERED


def test_the_counting_day_is_a_company_day(monkeypatch) -> None:
    contract = _contract("works")
    patch_charges(monkeypatch, "_charged_lines", lambda *a: [])
    patch_charges(
        monkeypatch,
        "load_display",
        lambda *a: SimpleNamespace(timezone=ZoneInfo("Africa/Lagos")),
    )
    patch_charges(monkeypatch, "company_day", lambda db, t, at: date(2026, 4, 20))
    charges.begin_paid_days(None, contract, INSTALLED)
    # midnight there is 23:00 the day before in UTC
    assert contract.counts_from == datetime(2026, 4, 19, 23, tzinfo=UTC)


@pytest.mark.parametrize(
    ("paid_at", "moved"),
    [
        (ORDERED, 10),
        (INSTALLED, 0),
        (INSTALLED + timedelta(days=3), 0),
        (None, 0),
    ],
)
def test_prepaid_days_begin_on_the_day_it_started(monkeypatch, paid_at, moved) -> None:
    row = _row()
    contract = _contract("works")
    patch_charges(monkeypatch, "company_midnight", lambda db, t, day: day)
    patch_charges(monkeypatch, "_charged_lines", lambda *a: [uuid.uuid4()])
    patch_charges(monkeypatch, "_asked", lambda *a: [row])
    patch_charges(
        monkeypatch, "line_state", lambda *a: SimpleNamespace(starts_at=paid_at)
    )
    patch_charges(monkeypatch, "company_day", lambda db, t, at: at.date())
    patch_charges(monkeypatch, "write_audit_event", lambda *a, **k: None)
    # a stand-in: no upgrade waits (their days move too, row 11 of the reading)
    db = SimpleNamespace(scalars=lambda *a: [])
    charges.begin_paid_days(db, contract, INSTALLED)
    assert row.moved_days == moved


@pytest.mark.parametrize("rule", [None, "order"])
def test_only_the_day_it_works_rule_moves_anything(monkeypatch, rule) -> None:
    patch_charges(monkeypatch, "_charged_lines", lambda *a: pytest.fail("read"))
    charges.begin_paid_days(None, _contract(rule), INSTALLED)


def test_nothing_waits_until_the_list_of_plans_is_given() -> None:
    charges.bind_installed_plans(None)
    assert not charges.installed_plans_bound()
    assert charges.count_rule_for(None, uuid.uuid4(), uuid.uuid4()) is None


@pytest.mark.parametrize(
    ("state", "stands"),
    [
        ("waiting", False),
        ("withdrawn", False),
        ("taken_back", False),
        ("paid", True),
        ("invoiced", True),
        ("needs_a_look", True),
    ],
)
def test_a_line_only_asked_has_not_started(monkeypatch, state, stands) -> None:
    monkeypatch.setattr(
        sold,
        "line_state",
        stand_in(sold.line_state, lambda *a: SimpleNamespace(state=state)),
    )
    assert sold._stands(None, uuid.uuid4(), _row()) is stands
