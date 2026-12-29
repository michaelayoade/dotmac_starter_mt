"""A figure that is no longer shared is taken back. Written new, not run."""

from __future__ import annotations

from contextlib import nullcontext
from datetime import UTC, date, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_compliance_reporting import figure_share


@pytest.fixture(autouse=True)
def _company_days(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(figure_share, "company_day", lambda db, tenant, at: at.date())


class Outcome:
    def __init__(self, counters):
        self.counters = counters


class Run:
    started_at = datetime(2027, 1, 10, tzinfo=UTC)


def test_a_line_naming_another_figure_takes_the_old_one_back(monkeypatch) -> None:
    Run.__module__ = __name__
    globals()["JobOutcome"] = Outcome
    old = ("accounting.revenue", date(2026, 10, 1), date(2026, 12, 31))
    reads = iter([[(uuid4(), "accounting.assets", False, None)], [old]])
    db = SimpleNamespace(execute=lambda query: SimpleNamespace(all=lambda: next(reads)))
    sessions = SimpleNamespace(transaction=lambda: nullcontext(db))
    kept: list = []
    monkeypatch.setattr(figure_share, "resolve", lambda *a, **k: 0)
    monkeypatch.setattr(figure_share, "company_zone", lambda *a: UTC)
    monkeypatch.setattr(
        figure_share, "_keep", lambda _db, _tenant, *args: kept.append(args) or True
    )

    figure_share.job(sessions, SimpleNamespace(tenant_id=uuid4()), Run())

    code, first, last, values = kept[0]
    assert (code, first, last) == old
    assert (values["value"], values["left_out"]) == (None, "no longer shared")


def test_taking_back_keeps_nothing_beside_it() -> None:
    row = SimpleNamespace(value="100", earlier="90", currency="NGN", left_out=None)
    db = SimpleNamespace(get=lambda *a, **k: row)

    figure_share._keep(
        db,
        uuid4(),
        "accounting.revenue",
        date(2026, 10, 1),
        date(2026, 12, 31),
        dict(figure_share._TAKEN_BACK),
    )

    assert (row.value, row.earlier, row.currency) == (None, None, None)
