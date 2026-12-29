"""The overdue figure: as it stands, the change since the day before, by age."""

from __future__ import annotations

import uuid
from contextlib import nullcontext
from datetime import UTC
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from dotmac_billing import overdue
from dotmac_kernel import measures
from dotmac_kernel.measures import Part, Reading
from dotmac_kernel.page_types import Measured
from dotmac_staff_workspace import measured_parts

MEASURE = overdue.MEASURES[0]


def test_they_fit_their_data() -> None:
    for measure in overdue.MEASURES:
        assert measures.check_measure(measure, overdue.DATASETS[0]) == ""


def test_not_known_is_counted_apart() -> None:
    assert [m.where["postpaid"] for m in overdue.MEASURES] == ["yes", "not known"]


def _reading(number: int, amount: int, *parts: Part) -> Reading:
    money = (Part("", Decimal(amount), number, "EUR"),)
    return Reading(MEASURE, Decimal(amount), number, (), "EUR", money, parts)


@pytest.mark.parametrize("whose", ["mine", "all"])
def test_what_who_chases_sees(monkeypatch: pytest.MonkeyPatch, whose: str) -> None:
    today = _reading(
        3,
        300,
        Part("90+", Decimal(100), 1, "EUR"),
        Part("1-30", Decimal(200), 2, "EUR"),
    )
    readings = [today, _reading(4, 350)]

    class Words:
        def __init__(self, *args: Any) -> None: ...

        def text(self, word: Any, module: str) -> str:
            return word.default

    for name, value in {
        "WordBook": Words,
        "measures": lambda: (MEASURE,),
        "company_zone": lambda db, tenant: UTC,
        "resolve_value": lambda *args, **said: 5,
        "open_list": lambda *args: None,
        "figure_guard": lambda db: nullcontext(),
        "read": lambda *args, **said: readings.pop(0),
    }.items():
        monkeypatch.setattr(measured_parts, name, value)
    data = SimpleNamespace(
        code="billing.overdue", dated=True, permission="p", sees_all=None
    )
    monkeypatch.setattr(measures, "installed_datasets", lambda: (data,))
    request = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(wording_registry=None)),
        query_params={},
    )
    drawn = measured_parts.block(
        request,
        None,
        SimpleNamespace(id=uuid.uuid4()),
        SimpleNamespace(id=uuid.uuid4()),
        Measured("figures", "Figures", whose=whose),
        lambda right: right == "p",
    )
    total, young, old = drawn["figures"]
    assert "300" in total["value"] and total["cases"] == "Cases: 3"
    assert "-" in total["period"] and "50" in total["period"]
    assert "Cases -1" in total["period"]
    assert [young["label"], old["label"]] == ["Overdue: 1-30", "Overdue: 90+"]
    assert young["cases"] == "Cases: 2"
