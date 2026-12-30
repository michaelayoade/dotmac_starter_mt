"""With Payments switched off, "can't be asked" never reads as "nothing open"."""

from __future__ import annotations

from importlib import import_module
from uuid import uuid4

import pytest
from dotmac_kernel.contributions import Absence
from dotmac_kernel.exceptions import ConflictError
from dotmac_payroll import references as payroll_references
from dotmac_payroll.pay import Refused
from dotmac_tax import references as tax_references


@pytest.mark.parametrize(
    "module,point",
    [
        ("dotmac_payroll.manifest", "payroll.open_references"),
        ("dotmac_tax.manifest", "tax.open_references"),
        ("dotmac_projects.manifest", "projects.task_file_readers"),
        ("dotmac_work_orders.manifest", "work_orders.order_held"),
        ("dotmac_settings_admin.history", "audit_history.hidden"),
    ],
)
def test_it_is_asked_also_while_the_giver_is_off(module: str, point: str) -> None:
    found = import_module(module).module.extension_points
    assert next(p for p in found if p.name == point).absent is Absence.STILL_ASKED


def test_salary_refuses_where_an_open_reference_cannot_be_asked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(payroll_references, "asked", lambda: None)
    monkeypatch.setattr(
        payroll_references, "is_absent", lambda code: code == "payments"
    )
    with pytest.raises(Refused, match="Switch Payments on"):
        payroll_references.open_reference(None, uuid4(), "account", "pfa", "NGN")


def test_tax_refuses_where_an_open_reference_cannot_be_asked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(tax_references, "asked", lambda: None)
    monkeypatch.setattr(tax_references, "is_absent", lambda code: code == "payments")
    with pytest.raises(ConflictError, match="Switch Payments on"):
        tax_references.waiting_references(None, uuid4(), [uuid4()])


def test_payments_never_used_holds_no_open_reference(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """D-1958: nothing was ever asked for, so nothing has to be switched on."""
    for references in (payroll_references, tax_references):
        monkeypatch.setattr(references, "asked", lambda: None)
        monkeypatch.setattr(references, "is_absent", lambda code: code == "payments")
        monkeypatch.setattr(references, "never_on", lambda: frozenset({"payments"}))

    assert (
        payroll_references.open_reference(None, uuid4(), "account", "pfa", "NGN")
        is None
    )
    assert tax_references.waiting_references(None, uuid4(), [uuid4()]) == []
