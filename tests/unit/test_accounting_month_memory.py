"""A check whose module is gone from the program is said as not checked, stops
the month where it was set to, and stays shown after a person stops asking."""

# ruff: noqa: F811 - the imported fixture is the argument
from __future__ import annotations

from datetime import UTC, date, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_accounting import month_end, month_memory
from dotmac_accounting.manifest import module
from dotmac_accounting.models import MonthCheckAsked

from tests.unit.test_accounting_service import TENANT, db  # noqa: F401

_NOW = datetime(2026, 8, 2, tzinfo=UTC)
_MONTH = (date(2026, 7, 1), date(2026, 7, 31))


@pytest.fixture(autouse=True)
def _banking_gone(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(month_end, "_sources", lambda: [])
    # the real history writer: it refuses a word no manifest declares
    assert "accounting.month_check.stopped" in module.audit_actions


def test_a_remembered_block_stops_until_somebody_stops_asking(db) -> None:
    db.add(
        MonthCheckAsked(
            id=uuid4(),
            tenant_id=TENANT,
            code="banking_reconciliations",
            label="Bank reconciliations not approved",
            level="block",
            asked_by="banking",
            set_by="A Person",
            asked_at=_NOW,
        )
    )
    db.flush()

    (found,) = month_end.standing(db, TENANT, *_MONTH)
    assert found.level == "block"
    said = "banking not checked: Bank reconciliations not approved"
    assert found.items == [(f"{said} (asked for by A Person)", "", "")]

    (line,) = month_memory.months_asking(db, TENANT, frozenset({"mod_banking"}))
    assert line.startswith("Months ask it for a check (block): ")
    assert month_memory.months_asking(db, TENANT, frozenset({"mod_tax"})) == []

    ctx = SimpleNamespace(db=db, tenant_id=TENANT, actor_id="user:a", now=_NOW)
    month_memory.stop_asking(
        ctx, str(uuid4()), {"check": "banking_reconciliations", "why": "made-up"}
    )
    assert month_end.standing(db, TENANT, *_MONTH) == []
    period = SimpleNamespace(
        id=uuid4(), tenant_id=TENANT, start_date=_MONTH[0], end_date=_MONTH[1]
    )
    (line,) = month_end.left_open(db, period, _NOW)
    assert (line.what, line.item) == (said, "no longer asked: made-up")
