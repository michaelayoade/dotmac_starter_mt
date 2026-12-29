"""The "My work" payslip link leads to the person's own payslips. Not run."""

from __future__ import annotations

from uuid import uuid4

import pytest
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_payroll import payroll_days


def test_it_names_my_records_of_payslips(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        payroll_days,
        "posted_periods",
        stand_in(
            payroll_days.posted_periods, lambda *a, **k: [("2026-03-01", "2026-03-31")]
        ),
    )
    rows = payroll_days._my_payslips(None, uuid4(), uuid4())  # type: ignore[arg-type]
    assert [path for _, path in rows] == ["my/records/payroll.payslip"]
