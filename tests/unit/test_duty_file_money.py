"""D-1717: the accounting month is asked about only for a file that may hold an
amount, and the data says which holds none. Written new, not run."""

from __future__ import annotations

import uuid
from datetime import date
from types import SimpleNamespace
from typing import Any

import pytest
from dotmac_compliance_reporting import duty_file, regulator_figures
from dotmac_kernel.datasets import ColumnType, Dataset, SourceColumn
from dotmac_reporting import duty_files

_DAY = date(2026, 2, 28)
_OPEN = "the month still has open items"


def _data(*columns: SourceColumn, **said: Any) -> Dataset:
    return Dataset(
        code="zzm.data",
        label="Made up",
        permission="zzm.read",
        reader=SimpleNamespace(),
        columns=columns or (SourceColumn("number"),),
        **said,
    )


def _why(monkeypatch: pytest.MonkeyPatch, made: Any) -> str:
    monkeypatch.setattr(duty_file, "_figures_open", lambda *a: [_OPEN])
    monkeypatch.setattr(duty_file, "_mail_connected", lambda *a: True)
    duty = SimpleNamespace(tenant_id=uuid.uuid4(), send_since=_DAY, file_job_since=_DAY)
    period = SimpleNamespace(period_start=_DAY, period_end=_DAY)
    return duty_file._why_held(None, duty, period, made)


@pytest.mark.parametrize(
    ("said", "why"), [({"money": False}, ""), ({"money": True}, _OPEN), ({}, _OPEN)]
)
def test_only_a_file_that_may_hold_money_waits_for_the_month(
    monkeypatch: pytest.MonkeyPatch, said: dict[str, bool], why: str
) -> None:
    made = SimpleNamespace(faults="", unconfirmed=False, **said)
    assert _why(monkeypatch, made) == why


@pytest.mark.parametrize(
    ("kind", "said"),
    [
        (ColumnType.MONEY, {}),
        (ColumnType.DECIMAL, {"currencies": {"amount": "currency"}}),
    ],
)
def test_data_with_an_amount_cannot_say_it_holds_none(
    kind: ColumnType, said: dict[str, Any]
) -> None:
    columns = (SourceColumn("amount", type=kind), SourceColumn("currency"))
    with pytest.raises(ValueError, match="holds no money"):
        _data(*columns, holds_no_money=True, **said)


@pytest.mark.parametrize(
    ("declared", "columns", "may"),
    [
        (True, ("number",), False),
        (False, ("number",), True),
        (True, ("number", "own_field"), True),
        (True, ("number", "customer.name"), True),
    ],
)
def test_the_file_of_data_that_says_nothing_or_more_may_hold_money(
    monkeypatch: pytest.MonkeyPatch,
    declared: bool,
    columns: tuple[str, ...],
    may: bool,
) -> None:
    data = _data(holds_no_money=declared)
    monkeypatch.setattr(duty_files, "find_dataset", lambda code: data)
    assert duty_files._may_hold_money(data, columns) is may


@pytest.mark.parametrize(
    ("figures", "currency", "none"),
    [
        ("zzm.complaints, people.headcount", "", True),
        ("zzm.complaints, zzm.taken", "", False),
        ("zzm.complaints", "NGN", False),
        ("zzm.complaints, other_app:zzm.complaints", "", False),
        ("zzm.complaints, no.such", "", False),
    ],
)
def test_the_regulators_file_is_judged_figure_by_figure(
    monkeypatch: pytest.MonkeyPatch, figures: str, currency: str, none: bool
) -> None:
    known = (
        SimpleNamespace(code="zzm.complaints", unit="count"),
        SimpleNamespace(code="zzm.taken", unit="money"),
    )
    monkeypatch.setattr(regulator_figures.headcount, "MEASURE", "people.headcount")
    monkeypatch.setattr(regulator_figures, "measures", lambda: known)
    monkeypatch.setattr(regulator_figures, "resolve", lambda *a, **k: figures)
    monkeypatch.setattr(regulator_figures, "company_zone", lambda *a: None)
    monkeypatch.setattr(regulator_figures, "_rows", lambda *a: [{"currency": currency}])
    found = regulator_figures.without_amounts(
        None, uuid.uuid4(), None, first=_DAY, last=_DAY, now=None
    )
    assert found is none
