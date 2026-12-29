"""Retired things come back, and an approval is taken back until filing."""

from __future__ import annotations

from dotmac_banking.models import BankInstitution
from dotmac_tax.models import StatutoryReportDefinition, TaxReturn


def _steps(model):
    return {a.code: a for a in model.__kind__.lifecycle.actions}


def test_a_retired_bank_and_layout_come_back() -> None:
    for model in (BankInstitution, StatutoryReportDefinition):
        steps = _steps(model)
        assert steps["retire"].undone_by == "use_again"
        assert steps["use_again"].from_states == ("retired",)
        assert steps["use_again"].to == "active"


def test_a_prepared_return_goes_back_to_draft() -> None:
    step = _steps(TaxReturn)["back_to_draft"]
    assert step.from_states == ("prepared",)
    assert step.to == "draft"
    assert step.reason


def test_only_an_unfiled_approval_is_taken_back() -> None:
    step = _steps(TaxReturn)["withdraw_approval"]
    assert step.from_states == ("approved",)
    assert step.to == "prepared"
    assert step.reason
