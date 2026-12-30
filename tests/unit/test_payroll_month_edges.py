"""P1 to P5: hours are neither lost nor paid twice around the edges. Not run."""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.exceptions import ConflictError
from dotmac_payroll import month_figures


@pytest.mark.parametrize(
    ("today", "leaving", "refused"),
    [
        (date(2026, 3, 25), None, True),
        (date(2026, 4, 1), None, False),
        (date(2026, 3, 21), date(2026, 3, 20), False),
        (date(2026, 3, 20), date(2026, 3, 20), True),
    ],
)
def test_a_month_is_confirmed_when_it_is_over(
    monkeypatch: pytest.MonkeyPatch, today: date, leaving: date | None, refused: bool
) -> None:
    monkeypatch.setattr(month_figures, "company_day", lambda *a: today)
    monkeypatch.setattr(
        month_figures,
        "active_contributions",
        lambda point: (SimpleNamespace(leaving=lambda *a: leaving),),
    )
    row = SimpleNamespace(
        tenant_id=uuid4(),
        employee_ref="made-up",
        period_start=date(2026, 3, 1),
        period_end=date(2026, 3, 31),
    )
    if refused:
        with pytest.raises(ConflictError):
            month_figures._month_is_over(None, row)
    else:
        month_figures._month_is_over(None, row)
