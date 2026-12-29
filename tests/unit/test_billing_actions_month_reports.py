"""What is declared for the new actions, the month items and the reports."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

from dotmac_billing import account_pages, invoice_page, month  # noqa: F401
from dotmac_billing.manifest import module
from dotmac_billing.report_datasets import REPORTS


def _actions():
    return {a.code: a for a in invoice_page.INVOICE.kind.declared.spec.actions}


def test_many_invoices_are_sent_together_and_nothing_else_is_done_so() -> None:
    offered = _actions()
    assert offered["send"].bulk
    for code in ("pay_link", "tax_withheld", "reverse_withheld", "void"):
        if code in offered:
            assert not offered[code].bulk
    assert {"tax_withheld", "reverse_withheld"} <= set(offered)


def test_the_month_names_what_is_still_open() -> None:
    said = {
        c.entry.code
        for c in module.contributions
        if c.point == "accounting.month_open_items"
    }
    assert said == {p.code for p in month.MONTH_ITEMS}
    assert {"billing_daily_totals", "billing_taken_back"} <= said
    for spec in month.MONTH_SPECS:
        assert spec.default == "warn"


def test_two_reports_are_on_the_finance_dashboard() -> None:
    finance = {r.code for r in REPORTS if r.dashboard == "accounting.finance"}
    assert {"billing.customer_ageing", "billing.customer_totals"} <= finance


def test_totals_are_named_by_day_and_currency_only_where_they_are_made(
    monkeypatch,
) -> None:
    from datetime import date

    item = next(p.target for p in month.MONTH_ITEMS if p.code == "billing_daily_totals")
    orders = [
        SimpleNamespace(entry={"currency": "EUR", "lines": [1]}, day=d)
        for d in (3, 3, 40)
    ]
    monkeypatch.setattr(month, "has_books", lambda: False)
    monkeypatch.setattr(month, "kept_not_sent", lambda db, tenant: orders)
    monkeypatch.setattr(month, "_day_of", lambda o: date(2031, 1 + o.day // 31, 3))
    for on in (False, True):
        monkeypatch.setattr(month, "resolve", lambda *a, _on=on, **k: _on)
        found = item.open_in(None, uuid4(), date(2031, 1, 1), date(2031, 1, 31))
        assert found == ([("2031-01-03 EUR: not totalled", "", "")] if on else [])


def test_t1_a_taking_back_has_its_own_line_and_own_books_make_none(
    monkeypatch,
) -> None:
    from datetime import date

    items = {p.code: p.target for p in month.MONTH_ITEMS}
    back = SimpleNamespace(
        entry={"currency": "", "lines": []}, owner="payroll", document_id="d1"
    )
    monkeypatch.setattr(month, "kept_not_sent", lambda db, tenant: [back])
    monkeypatch.setattr(month, "_day_of", lambda o: date(2031, 1, 3))
    monkeypatch.setattr(month, "resolve", lambda *a, **k: True)
    span = (None, uuid4(), date(2031, 1, 1), date(2031, 1, 31))

    monkeypatch.setattr(month, "has_books", lambda: False)
    assert items["billing_daily_totals"].open_in(*span) == []
    (said,) = items["billing_taken_back"].open_in(*span)
    assert said[0] == "2031-01-03 payroll d1: taken back, still in the old books"
    assert items["billing_taken_back"].level is None

    monkeypatch.setattr(month, "has_books", lambda: True)
    assert items["billing_taken_back"].open_in(*span) == []
