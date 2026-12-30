"""Customer contracts (not run)."""

from __future__ import annotations

from datetime import date

from dotmac_commercial_agreements.contract_days import CONTRACT_RENEWS
from dotmac_commercial_agreements.contract_models import CustomerContract
from dotmac_commercial_agreements.contract_rules import (
    AUTO_RENEWAL,
    CUSTOMER_NOTICE_DAYS,
    OPEN,
    add_months,
    last_day,
    next_end,
)
from dotmac_commercial_agreements.manifest import module as core
from dotmac_commercial_agreements.screens import module


def test_without_an_end_the_notice_is_the_whole_wait() -> None:
    assert last_day(date(2027, 1, 1), 30, None, 0) == date(2027, 1, 31)


def test_a_renewing_term_ends_at_the_first_end_that_leaves_the_notice() -> None:
    assert last_day(date(2027, 1, 1), 30, date(2027, 12, 31), 12) == date(2027, 12, 31)
    assert last_day(date(2027, 12, 15), 30, date(2027, 12, 31), 12) == date(
        2028, 12, 31
    )


def test_a_fixed_term_is_not_cut_short_by_a_notice() -> None:
    assert last_day(date(2027, 1, 1), 30, date(2027, 6, 30), 0) == date(2027, 6, 30)


def test_a_month_end_does_not_drift() -> None:
    assert add_months(date(2027, 1, 31), 1) == date(2027, 2, 28)
    assert last_day(date(2027, 3, 1), 0, date(2027, 1, 31), 1) == date(2027, 3, 31)
    # renewed once to February's last day: the next term is the 31st again
    feb, signed = date(2027, 2, 28), date(2027, 1, 31)
    assert next_end(signed, feb, 1) == date(2027, 3, 31)
    assert last_day(date(2027, 3, 1), 0, feb, 1, signed) == date(2027, 3, 31)


def test_contracts_are_the_app_with_screens_only() -> None:
    tables = {"customer_contracts", "contract_services", "contract_versions"}
    assert tables <= set(module.tables)
    assert core.datasets == ()


def test_no_price_is_kept_on_a_contract() -> None:
    said = set(CustomerContract.__table__.columns.keys())
    assert not said & {"price", "amount", "currency", "total"}


def test_renewing_by_itself_starts_off_and_the_customer_is_told_first() -> None:
    assert AUTO_RENEWAL.default is False
    assert CUSTOMER_NOTICE_DAYS.default > 0
    assert CONTRACT_RENEWS.audiences == ("customer",)


def test_the_status_moves_by_declared_actions_only() -> None:
    from dotmac_kernel.doctype import kind_of

    found = kind_of(CustomerContract.__table__)
    assert found is not None
    codes = {a.code: (a.from_states, a.to) for a in found.lifecycle.actions}
    assert codes["give_notice"] == (("open",), "notice")
    assert codes["keep"] == (("notice",), "open")
    assert codes["end"] == (("open", "notice"), "ended")


def test_no_new_version_while_notice_runs() -> None:
    assert OPEN == ("open",)


def test_the_daily_run_has_the_change_right_and_no_more() -> None:
    (job,) = module.jobs
    assert job.permissions == ("commercial_agreements.contract.change",)


def test_only_the_accounts_own_sign_in_gives_notice_in_the_portal() -> None:
    from dotmac_kernel.doctype import kind_of
    from dotmac_kernel.web_surfaces import CUSTOMER

    found = kind_of(CustomerContract.__table__)
    assert found is not None
    (said,) = (s for s in found.shown if s.audience == CUSTOMER)
    assert said.actions == ("customer_notice", "customer_keep")
    # no need and no acting: a portal role gives nobody else these
    assert not said.needs and not said.acting
    codes = {a.code: (a.from_states, a.to) for a in found.lifecycle.actions}
    assert codes["customer_notice"] == (("open",), "notice")
    assert codes["customer_keep"] == (("notice",), "open")


def test_the_customers_own_steps_are_no_staff_members() -> None:
    (own,) = (
        p for p in module.permissions if p.code == "commercial_agreements.contract.self"
    )
    assert own.default_roles == (own.code,) and own.sensitive


def test_only_an_end_the_customer_was_told_of_renews(monkeypatch) -> None:
    from types import SimpleNamespace

    from dotmac_commercial_agreements import contract_rules

    monkeypatch.setattr(contract_rules, "may_renew", lambda db, tenant_id: True)
    term = SimpleNamespace(
        tenant_id=None, renews_months=12, ends_on=date(2027, 12, 31), told_for=None
    )
    assert not contract_rules.renewal_due(None, term)
    term.told_for = date(2026, 12, 31)  # last term's telling
    assert not contract_rules.renewal_due(None, term)
    term.told_for = term.ends_on
    assert contract_rules.renewal_due(None, term)


def test_telling_in_time_starts_at_fourteen_days() -> None:
    from dotmac_commercial_agreements.contract_rules import TOLD_IN_TIME_DAYS

    assert TOLD_IN_TIME_DAYS.default == 14 < CUSTOMER_NOTICE_DAYS.default


def test_an_ended_contract_tells_nobody_to_cut_a_service_off() -> None:
    from dotmac_commercial_agreements.contract_days import CONTRACT_ENDED, TEXTS

    (said,) = (t for t in TEXTS if t.code == CONTRACT_ENDED.code)
    assert "go on until somebody ends them" in said.body


def test_renewing_is_a_declared_action_without_a_new_status() -> None:
    from dotmac_kernel.doctype import kind_of

    found = kind_of(CustomerContract.__table__)
    assert found is not None
    (renew,) = (a for a in found.lifecycle.actions if a.code == "renew")
    assert renew.from_states == ("open",) and not renew.to


def test_staff_add_files_to_a_contract_in_any_state() -> None:
    from dotmac_kernel.doctype import kind_of

    found = kind_of(CustomerContract.__table__)
    assert found is not None
    assert set(found.files or ()) == {"open", "notice", "ended", "cancelled"}
