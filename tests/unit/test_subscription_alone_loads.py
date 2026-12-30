"""Subscriptions without money flows and billing: the package loads, and the
composition that charges nothing differs from the charging one only in what
charges."""

from __future__ import annotations

import subprocess
import sys
import textwrap

import pytest
from dotmac_kernel.exceptions import ConflictError
from dotmac_subscriptions import money
from dotmac_subscriptions.charged_elsewhere import module_charged_elsewhere
from dotmac_subscriptions.manifest import module

_ONLY_CHARGING = {"credit_unused_days", "settle_upgrades", "charge_run"}


def test_the_package_loads_with_money_flows_and_billing_blocked() -> None:
    # in a process of its own: here both are loaded already
    code = textwrap.dedent(
        """
        import sys
        sys.modules["dotmac_money_flows"] = sys.modules["dotmac_billing"] = None
        import dotmac_subscriptions
        from dotmac_subscriptions import charges, pages, sold, jobs, stop_warnings
        from dotmac_subscriptions.charged_elsewhere import module_charged_elsewhere
        from dotmac_subscriptions.charged_elsewhere_with_notices import (
            module_charged_elsewhere_with_notices,
        )
        assert not hasattr(dotmac_subscriptions, "module")
        assert "money_flows" not in module_charged_elsewhere.tenant_dependencies
        """
    )
    subprocess.run([sys.executable, "-c", code], check=True)  # noqa: S603


@pytest.mark.parametrize("blocked", [(), ("dotmac_money_flows", "dotmac_billing")])
def test_it_sets_up_its_tables_with_nothing_imported_before_it(
    blocked: tuple[str, ...],
) -> None:
    code = textwrap.dedent(
        f"""
        import sys
        for name in {blocked!r}:
            sys.modules[name] = None
        import dotmac_subscriptions
        from sqlalchemy.orm import configure_mappers
        configure_mappers()
        """
    )
    subprocess.run([sys.executable, "-c", code], check=True)  # noqa: S603


def test_alone_has_the_same_rights_settings_and_points() -> None:
    alone = module_charged_elsewhere
    assert alone.code == module.code
    assert alone.permissions == module.permissions
    assert alone.settings_pages == module.settings_pages
    assert alone.extension_points == module.extension_points
    assert alone.tables == module.tables
    assert set(alone.contributions) < set(module.contributions)


def test_alone_runs_the_terms_and_nothing_that_charges() -> None:
    alone = {job.code for job in module_charged_elsewhere.jobs}
    charging = {job.code for job in module.jobs}
    assert alone == (charging - _ONLY_CHARGING) | {"terms_run"}
    assert [task.code for task in module_charged_elsewhere.tasks] == [
        "check_next_period"
    ]
    # a right of an uncomposed module would refuse the start
    for work in (*module_charged_elsewhere.jobs, *module_charged_elsewhere.tasks):
        assert not [r for r in work.permissions if r.startswith("billing.")]


def test_with_nobody_charging_a_question_is_none_and_an_ask_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(money, "_giver", lambda: None)
    assert money.charge_state(None, None, None) is None
    assert money.accounts_of(None, None, None) == ()
    assert money.charging_from(None, None) is None
    for ask in (money.ask_for_charges, money.credit_unused, money.lock_account):
        with pytest.raises(ConflictError, match="Charged elsewhere"):
            ask()


def test_with_nobody_charging_there_is_no_charge_to_write(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(money, "_giver", lambda: None)
    assert money.charge(kind="service") is None
    assert money.charge_key("subscriptions", "line", "a", "1") is None
    assert money.period_owed(waiting=True) is None
    assert isinstance(money.refused("paid_period_not_found"), ConflictError)
    # "none stand" would read as settled: it says it can't look
    with pytest.raises(ConflictError, match="Charged elsewhere"):
        money.open_charges(None, None, "subscriptions")
