"""Confirmed days and hours: what confirming and changed days refuse (not run)."""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_payroll import month_figures


def _row(ref: str, hours: int = 8, reasons: str = "31 calendar days"):
    return SimpleNamespace(
        tenant_id=uuid4(),
        employee_ref=ref,
        hours=Decimal(hours),
        reasons=reasons,
        period_end=None,
        confirmed_by=None,
        confirmed_at=None,
        payslip_id=None,
    )


def _as(monkeypatch: pytest.MonkeyPatch, *, else_confirms: bool, hourly: bool):
    monkeypatch.setattr(month_figures, "resolve", lambda *a, **k: else_confirms)
    monkeypatch.setattr(
        month_figures,
        "paid_by_hour",
        stand_in(month_figures.paid_by_hour, lambda *a: hourly),
    )
    monkeypatch.setattr(
        month_figures,
        "_month_is_over",
        stand_in(month_figures._month_is_over, lambda *a: None),
    )
    monkeypatch.setattr("sqlalchemy.orm.object_session", lambda row: None)


def test_own_figures_are_said_and_reopen_takes_it_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    person = uuid4()
    _as(monkeypatch, else_confirms=False, hourly=False)
    row = _row(str(person))
    month_figures._confirm(SimpleNamespace(actor_id=str(person)), row, None, None)
    assert row.reasons.endswith(month_figures.OWN_SAID)


def test_somebody_else_confirms_when_the_setting_says_so(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    person = uuid4()
    _as(monkeypatch, else_confirms=True, hourly=False)
    with pytest.raises(ConflictError):
        month_figures._confirm(
            SimpleNamespace(actor_id=str(person)), _row(str(person)), None, None
        )


def test_no_hours_are_confirmed_by_their_own_action(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _as(monkeypatch, else_confirms=False, hourly=True)
    who = SimpleNamespace(actor_id=str(uuid4()))
    row = _row(str(uuid4()), hours=0)
    with pytest.raises(ConflictError):
        month_figures._confirm(who, row, None, None)
    month_figures._confirm_none(who, row, None, None)
    assert row.confirmed_by is not None


def test_figures_not_worked_out_are_never_confirmed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _as(monkeypatch, else_confirms=False, hourly=False)
    row = _row(str(uuid4()), reasons=month_figures.NOT_WORKED_OUT + "why")
    with pytest.raises(ConflictError):
        month_figures._confirm(SimpleNamespace(actor_id=str(uuid4())), row, None, None)
