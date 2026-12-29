"""While the tax module is switched off no day is totalled; once it is on again
every day held goes out once, with its VAT (D-1469)."""

from __future__ import annotations

from datetime import date, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_billing import daily_total, month, vat_sent
from dotmac_kernel.testing.stand_ins import stand_in

_NOW = datetime(2031, 3, 13, 9)


@pytest.fixture
def job(monkeypatch):
    made: list[str] = []
    monkeypatch.setattr(daily_total, "has_books", lambda: False)
    monkeypatch.setattr(daily_total, "resolve", lambda *a, **k: True)
    monkeypatch.setattr(
        daily_total, "kept_not_sent", stand_in(daily_total.kept_not_sent, lambda *a: [])
    )
    monkeypatch.setattr(
        daily_total.control_figure,
        "highest_totals",
        stand_in(daily_total.control_figure.highest_totals, lambda *a: {}),
    )
    monkeypatch.setattr(
        daily_total,
        "make_daily_totals",
        stand_in(daily_total.make_daily_totals, lambda *a: made.append("totals") or 1),
    )
    monkeypatch.setattr(
        daily_total.control_figure,
        "make_control_figure_apart",
        stand_in(
            daily_total.control_figure.make_control_figure_apart,
            lambda *a: made.append("figure") or (1, False),
        ),
    )

    def run() -> dict:
        context = SimpleNamespace(tenant_id=uuid4(), started_at=_NOW)
        return daily_total.daily_total_job(None, None, context).counters

    return run, made


def test_nothing_is_made_while_tax_is_switched_off(job, monkeypatch) -> None:
    run, made = job
    monkeypatch.setattr(vat_sent, "switched_off_keys", lambda point: {"tax"})
    assert run() == {"totals": 0, "waits_for_tax": 1}
    assert made == []
    monkeypatch.setattr(vat_sent, "switched_off_keys", lambda point: frozenset())
    assert run()["totals"] == 1
    assert made == ["totals", "figure"]


def test_an_application_without_tax_sends_as_before(job) -> None:
    run, made = job
    assert run()["control_figures"] == 1
    assert made == ["totals", "figure"]


def test_the_month_says_why_a_day_is_not_totalled(monkeypatch) -> None:
    item = next(p.target for p in month.MONTH_ITEMS if p.code == "billing_daily_totals")
    order = SimpleNamespace(entry={"currency": "NGN", "lines": [1]}, here=False)
    monkeypatch.setattr(month, "_unsent", stand_in(month._unsent, lambda *a: [order]))
    monkeypatch.setattr(month, "_day_of", lambda o: date(2031, 3, 11))
    monkeypatch.setattr(vat_sent, "switched_off_keys", lambda point: {"tax"})
    ((said, _, _),) = item.open_in(None, uuid4(), date(2031, 3, 1), date(2031, 3, 31))
    assert said.startswith("2031-03-11 NGN: not totalled: the tax module is")
