"""The ledger's definitions on its existing tables, and what is served from them."""

from __future__ import annotations

from dotmac_accounting import models
from dotmac_accounting.manifest import module
from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import check_kinds, rules_of

_DEFINED = (
    models.Account,
    models.AccountCategory,
    models.FiscalYear,
    models.FiscalPeriod,
    models.JournalEntry,
    models.JournalLine,
)


#: Written by commands only.
_BY_COMMAND = (models.FiscalPeriod,)


def test_no_form_writes_a_month_or_changes_a_journal() -> None:
    check_kinds()
    for model in _DEFINED:
        rules = rules_of(model.__table__)
        assert rules is not None and not rules.drafted
        assert rules.forms is (model not in _BY_COMMAND)
    changes_nothing = {
        "accounting.fiscal_period",
        "accounting.journal",
        "accounting.journal_line",
    }
    for data in module.datasets:
        if data.code not in changes_nothing:
            continue
        for column in data.columns:
            assert not (column.uses or Use(0)) & Use.CHANGE


def test_the_reopen_token_is_in_no_data() -> None:
    for data in module.datasets:
        assert "reopen_token" not in [column.name for column in data.columns]


def test_the_reports_are_pages_and_ask_their_own_right() -> None:
    pages = [s for s in module.web_surfaces if s.code == "reports"]
    assert len(pages) == 1
    assert {page.route_name for page in pages[0].pages} == {
        "accounting_reports_trial_balance",
        "accounting_reports_profit_and_loss",
        "accounting_reports_balance_sheet",
        "accounting_reports_account_ledger",
        "accounting_reports_not_booked",
        "accounting_reports_differences",
    }
