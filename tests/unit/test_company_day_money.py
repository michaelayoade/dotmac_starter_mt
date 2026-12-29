"""The day of money is the company's (D-1874, D-1875). Written, not run."""

from __future__ import annotations

import ast
import importlib.util
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel import display
from dotmac_kernel.money import DEFAULT_ROUNDING

_SCRIPT = Path(__file__).parents[2] / "scripts" / "company_day.py"


def _check() -> object:
    spec = importlib.util.spec_from_file_location("company_day_check", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    ("moment", "day"),
    [
        (datetime(2027, 1, 31, 22, 30, tzinfo=UTC), "2027-01-31"),  # 23:30 Lagos
        (datetime(2027, 1, 31, 23, 30, tzinfo=UTC), "2027-02-01"),  # 00:30 Lagos
    ],
)
def test_the_day_is_the_companys(
    monkeypatch: pytest.MonkeyPatch, moment: datetime, day: str
) -> None:
    lagos = SimpleNamespace(timezone=display.zone_named("Africa/Lagos"))
    monkeypatch.setattr(display, "load_display", lambda db, tenant: lagos)
    assert display.company_day(None, uuid4(), moment).isoformat() == day


def test_a_half_kobo_is_rounded_up_on_both_sides() -> None:
    share = Decimal("75.25") / 2
    assert share.quantize(Decimal("0.01"), rounding=DEFAULT_ROUNDING) == Decimal(
        "37.63"
    )


@pytest.mark.parametrize(
    "source",
    [
        "date.today()",
        "datetime.now(UTC).date()",
        "row.created_at.date()",
        "now = datetime.now(UTC)\nnow.date()",
        "moment.astimezone(UTC).date()",
        "sa.func.current_date()",
        "sa.func.date(Movement.occurred_at)",
        "q = 'SELECT 1 WHERE d < CURRENT_DATE'",
        "f'{row.issued_at:%Y-%m-%d}'",
        "datetime.fromisoformat(str(fact['issued_at'])).date()",
        "min(x.due_at for x in lines).date()",
        "first = db.scalar(select(func.min(Group.occurred_at)))\nfirst.date()",
        "row[1].date()",
    ],
)
def test_the_check_finds_a_day_from_world_time(source: str) -> None:
    found = vars(_check())["found"]
    assert list(found(ast.parse(source)))


@pytest.mark.parametrize(
    "source",
    [
        "datetime.now(zone).date()",
        "moment.astimezone(zone).date()",
        "company_day(db, tenant_id, datetime.now(UTC))",
        "sa.func.date(sa.func.timezone(zone, Movement.occurred_at))",
        "datetime.now(UTC).strftime('%Y-%m-%dT%H:%M:%SZ')",
        "f'{period.period_start:%Y-%m-%d}'",
        "f'{row.issued_at:%Y-%m-%d %H:%M}'",
        "f'{company_day(db, tenant_id, row.issued_at):%Y-%m-%d}'",
        "date.fromisoformat(fact['due_on'])",
        "first = db.scalar(select(func.min(Group.day)))\nf'{first:%Y-%m-%d}'",
    ],
)
def test_the_check_leaves_what_is_right(source: str) -> None:
    found = vars(_check())["found"]
    assert not list(found(ast.parse(source)))
