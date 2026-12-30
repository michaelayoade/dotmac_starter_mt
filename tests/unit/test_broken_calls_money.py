"""Paying ahead and the warning before a stop read their settings (D-1802).
Each case goes through the caller; what is stood in for lies below the call or
has its real signature."""

from __future__ import annotations

import inspect
from contextlib import nullcontext
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from dotmac_kernel import settings_resolver
from dotmac_money_flows import charging_switch
from dotmac_subscriptions import actions, next_period, stop_warnings

_NOW = datetime(2027, 3, 15, 12, tzinfo=UTC)


@pytest.fixture
def setting(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """What the settings hold: ``resolve`` and ``resolve_value`` are real."""
    held = SimpleNamespace(value=None, asked=[])
    real = inspect.signature(settings_resolver.resolve_with_source)

    def read(*args: Any, **how: Any) -> tuple[Any, str]:
        said = real.bind(*args, **how).arguments
        held.asked.append((said["key"], said["tenant_id"]))
        return held.value, "tenant"

    monkeypatch.setattr(settings_resolver, "resolve_with_source", read)
    return held


@pytest.mark.parametrize("offered", [True, False])
def test_the_press_to_pay_ahead_follows_the_setting(
    setting: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, offered: bool
) -> None:
    setting.value = offered
    record = SimpleNamespace(tenant_id=uuid4())
    monkeypatch.setattr(actions, "object_session", lambda _record: object())
    said = actions._no_paying_ahead(None, record)
    assert (said is None) is offered
    assert setting.asked == [("prepaid.buy_ahead", record.tenant_id)]


def test_a_quote_where_paying_ahead_is_off_is_refused(
    setting: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    setting.value = False
    contract: Any = SimpleNamespace(tenant_id=uuid4(), billing_account_id=uuid4())
    monkeypatch.setattr(next_period, "elsewhere", lambda _contract: False)
    with pytest.raises(next_period.NotOffered):
        next_period.quote(object(), contract, _NOW)  # type: ignore[arg-type]
    assert setting.asked == [("prepaid.buy_ahead", contract.tenant_id)]


def test_the_warning_job_looks_as_far_ahead_as_the_setting(
    setting: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    setting.value = 5
    looked: list[int] = []
    monkeypatch.setattr(stop_warnings, "running_job", lambda: object())
    monkeypatch.setattr(charging_switch, "PROVEN", True)  # the lock: its own cases
    monkeypatch.setattr(stop_warnings, "stops_apply", lambda db, tenant: True)
    monkeypatch.setattr(
        stop_warnings,
        "settings_display",
        lambda db, tenant: SimpleNamespace(timezone=UTC),
    )
    monkeypatch.setattr(
        stop_warnings, "_due", lambda db, tenant, now, days: looked.append(days) or []
    )
    sessions = SimpleNamespace(transaction=lambda: nullcontext(object()))
    context = SimpleNamespace(tenant_id=uuid4())
    stop_warnings.warn_prepaid(sessions, None, context)
    assert looked == [5]
    assert setting.asked == [("prepaid.warn_days", context.tenant_id)]


def test_what_is_off_is_read_as_far_ahead_as_the_setting(
    setting: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    setting.value = 5
    looked: list[date] = []
    monkeypatch.setattr(
        stop_warnings,
        "settings_display",
        lambda db, tenant: SimpleNamespace(timezone=UTC),
    )
    monkeypatch.setattr(
        stop_warnings,
        "_played",
        lambda db, tenant, now, account, customer, until: looked.append(until),
    )
    tenant = uuid4()
    assert stop_warnings._stopped(None, tenant, _NOW, uuid4(), None) is None  # type: ignore[arg-type]
    assert looked == [_NOW.date() + timedelta(days=5)]
    assert setting.asked == [("prepaid.warn_days", tenant)]
