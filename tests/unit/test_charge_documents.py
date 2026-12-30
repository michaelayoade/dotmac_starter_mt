"""The refusals of the invoice made from a charge that need no database. Never
a zero tax, never a tax the price didn't say."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from dotmac_billing import DocumentsRefused, tax_link
from dotmac_billing import documents as billed
from dotmac_kernel.money import Money, currency
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_money_flows import documents, funded_charge


def _result(amount: str, *inclusive: bool) -> SimpleNamespace:
    return SimpleNamespace(
        tax_amount=SimpleNamespace(amount=int(amount)),
        components=tuple(SimpleNamespace(inclusive=value) for value in inclusive),
    )


@pytest.mark.parametrize("said", [True, False])
def test_tax_rate_and_price_must_agree_on_tax_included(said: bool) -> None:
    with pytest.raises(DocumentsRefused) as refused:
        tax_link._priced_as_said(_result("7", not said), said)
    assert refused.value.code == "tax_inclusive_differs"
    tax_link._priced_as_said(_result("7", said), said)


def test_a_zero_tax_has_no_side_to_disagree_on() -> None:
    tax_link._priced_as_said(_result("0", False), True)


def test_a_category_nobody_mapped_is_refused_not_zero_rated(monkeypatch) -> None:
    monkeypatch.setattr(
        tax_link,
        "codes_for_category",
        stand_in(tax_link.codes_for_category, lambda *a, **k: (None, ())),
    )
    with pytest.raises(DocumentsRefused) as refused:
        tax_link._tax_fact(
            None,
            uuid4(),
            "standard",
            None,
            date(2027, 1, 1),
            source_ref="quote",
            customer_id=None,
            price_includes_tax=False,
        )
    assert refused.value.code == "tax_category_unmapped"


def _without_tax(monkeypatch, country: str = "", *, vat: bool = False) -> None:
    monkeypatch.setattr(billed, "taxes", lambda: None)
    monkeypatch.setattr(billed, "company_country", lambda *a: country)
    monkeypatch.setattr(billed, "resolve", lambda *a, **k: vat)


def _ask(category: str) -> billed.Taxed:
    return billed.taxed_of(
        None,
        uuid4(),
        category,
        Money.of(Decimal("100.00"), currency("NGN")),
        date(2027, 1, 1),
        source_ref="quote",
        customer_id=None,
        price_includes_tax=True,
    )


@pytest.mark.parametrize("category", ["standard", "", "exempt", "zero"])
def test_without_tax_and_charging_vat_nothing_is_answered(
    monkeypatch, category: str
) -> None:
    _without_tax(monkeypatch, vat=True)
    with pytest.raises(DocumentsRefused) as refused:
        _ask(category)
    assert refused.value.code == "tax_not_set_up"


def test_without_tax_an_exempt_charge_is_its_price(monkeypatch) -> None:
    _without_tax(monkeypatch, "NG")
    found = _ask("exempt")
    assert (found.net.amount, found.tax.amount, found.gross.amount) == (100, 0, 100)
    assert found.country == "NG"
    assert found.determine(datetime(2027, 1, 1, tzinfo=UTC))[3:] == ((), ())


def test_without_tax_a_country_nobody_said_stays_unsaid(monkeypatch) -> None:
    _without_tax(monkeypatch)
    assert _ask("exempt").country is None


def test_a_missing_partner_refuses_with_words_for_finance() -> None:
    with pytest.raises(DocumentsRefused) as refused:
        billed.partner("money_flows.nobody", "No module says who the company is.")
    assert refused.value.said == "No module says who the company is."


def test_a_part_of_a_period_is_the_part_of_the_price_rounded_once(monkeypatch) -> None:
    monkeypatch.setattr(
        documents,
        "load_display",
        lambda db, tenant_id: SimpleNamespace(timezone=ZoneInfo("UTC")),
    )
    charge = SimpleNamespace(
        price=Money.of(Decimal("10000.00"), currency("NGN")),
        starts_at=datetime(2026, 1, 1, tzinfo=UTC),
        ends_at=datetime(2026, 2, 1, tzinfo=UTC),
        days_moved=0,
    )
    part = documents._part_of(None, uuid4(), charge, datetime(2026, 1, 20, tzinfo=UTC))
    assert part.amount == Decimal("3870.97")  # 12 of 31 days


@pytest.mark.parametrize(
    ("due", "issued", "matches"),
    [
        (1, 1, True),
        (3, 3, True),  # the invoice could only be made later
        (3, 2, False),
        (2, None, False),
    ],
)
def test_a_prepaid_invoice_is_due_the_day_it_is_issued(due, issued, matches) -> None:
    def on(day):
        return None if day is None else datetime(2026, 1, day, tzinfo=UTC)

    command = SimpleNamespace(
        due_at=on(due), due_date_basis=SimpleNamespace(issued_at=on(issued))
    )
    assert funded_charge._due_matches(command, on(1)) is matches
