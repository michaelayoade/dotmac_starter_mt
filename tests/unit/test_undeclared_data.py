"""D-1799: a name of data nobody declares is refused, not answered with nothing."""

from __future__ import annotations

import inspect
from datetime import UTC, date, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_accounting.uses import _TaxCodes
from dotmac_kernel import contributions
from dotmac_kernel.contributions import ContributionError, read_data
from dotmac_kernel.page_lookups import seen_records
from dotmac_subscriptions import pages
from dotmac_subscriptions.pages import _vat_categories
from dotmac_tax import module as tax


@pytest.fixture(autouse=True)
def _tax_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    loaded = SimpleNamespace(codes=frozenset({"tax"}), absent=frozenset({"gone"}))
    monkeypatch.setattr(contributions, "_loaded", loaded)
    monkeypatch.setattr(contributions, "_active", {})
    monkeypatch.setattr(contributions, "_datasets", tuple(tax.datasets))


def test_a_name_nobody_declares_is_refused() -> None:
    ctx = SimpleNamespace(actor=None)
    with pytest.raises(ContributionError, match=r"tax\.tax_code"):
        read_data(ctx, "tax.tax_code", ("code",))
    with pytest.raises(ContributionError, match=r"tax\.tax_code"):
        seen_records(ctx, "tax.tax_code")  # type: ignore[arg-type]


def test_a_module_that_does_not_run_answers_nothing() -> None:
    assert read_data(SimpleNamespace(actor=None), "gone.thing", ("code",)) == ()


def test_both_readers_of_tax_data_name_what_they_mean() -> None:
    declared = {data.code for data in tax.datasets}
    assert {"tax.code", "tax.category_code"} <= declared
    assert '"tax.code"' in inspect.getsource(_TaxCodes.is_known_tax_key)
    # charging looks a CATEGORY up, never a tax's code
    assert pages._CATEGORIES == "tax.category_code"
    assert "_CATEGORIES" in inspect.getsource(_vat_categories)


def test_the_fields_the_readers_ask_are_on_the_list() -> None:
    from dotmac_kernel.datasets import Use

    data = next(d for d in tax.datasets if d.code == "tax.code")
    assert all(data.allows(name, Use.LIST) for name in ("code", "name", "status"))

    data = next(d for d in tax.datasets if d.code == "tax.category_code")
    assert all(data.allows(name, Use.LIST) for name in ("category", "starts_on"))


def _asked(may: bool) -> SimpleNamespace:
    return SimpleNamespace(
        can=lambda right: may, db=None, tenant_id=uuid4(), now=datetime.now(UTC)
    )


def test_each_category_once_from_its_first_day_and_no_vat(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    today = date(2026, 6, 1)
    monkeypatch.setattr(pages, "company_day", lambda *args: today)
    lines = [
        ("standard", date(2020, 1, 1)),
        ("standard", date(2025, 1, 1)),
        ("later", date(2027, 1, 1)),
        ("exempt", date(2020, 1, 1)),
    ]
    monkeypatch.setattr(
        pages,
        "read_data",
        lambda ctx, code, fields, limit: [
            {"category": word, "starts_on": day} for word, day in lines
        ],
    )
    assert _vat_categories(_asked(True)) == (  # type: ignore[arg-type]
        ("standard", "standard"),
        ("exempt", "No VAT"),
    )


def test_who_may_not_see_them_is_told_and_offered_nothing() -> None:
    assert _vat_categories(_asked(False)) == (  # type: ignore[arg-type]
        ("", "You may not see the VAT categories"),
    )


def test_without_a_tax_module_no_vat_is_the_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(contributions, "_datasets", ())
    monkeypatch.setattr(contributions, "_active", {})
    assert _vat_categories(_asked(False)) == (("exempt", "No VAT"),)  # type: ignore[arg-type]
