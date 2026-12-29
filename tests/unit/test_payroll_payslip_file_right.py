"""D-1030: a payslip's kept PDF asks the payslip's own right, not the run's."""

from __future__ import annotations

from uuid import uuid4

from dotmac_document_rendering import screens
from dotmac_payroll import documents


def _access() -> screens.IssuedAccess:
    (access,) = [
        c.entry
        for c in documents.module.contributions
        if c.point == screens.ACCESS_POINT
    ]
    return access


def test_the_run_right_alone_opens_no_payslip_file(monkeypatch) -> None:
    monkeypatch.setattr(screens, "_declared", lambda: {documents.RECORD: _access()})
    run_only = {"payroll.run.read"}.__contains__
    condition = screens._may_see(None, uuid4(), uuid4(), run_only)
    assert "false" in str(condition).lower()


def test_the_payslip_right_opens_it(monkeypatch) -> None:
    monkeypatch.setattr(screens, "_declared", lambda: {documents.RECORD: _access()})
    holds = {"payroll.payslip.read"}.__contains__
    condition = screens._may_see(None, uuid4(), uuid4(), holds)
    assert "false" not in str(condition).lower()
