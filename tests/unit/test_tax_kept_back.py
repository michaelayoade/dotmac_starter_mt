"""A customer's tax treatment says a tax they keep back; an invoice then
expects it, and that part is never chased. Made-up data only."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from decimal import Decimal
from types import SimpleNamespace

import pytest
from dotmac_collections import billing_link
from dotmac_kernel.money import Money, currency
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_money_flows import settle
from dotmac_tax import treatments


def test_the_part_kept_back_is_not_chased(monkeypatch) -> None:
    naira = currency("NGN")
    monkeypatch.setattr(
        billing_link,
        "withholding_waiting",
        stand_in(billing_link.withholding_waiting, lambda *a, **kw: Decimal("5")),
    )
    scope = SimpleNamespace()
    document = uuid.uuid4()
    for open_, chased in (("100", "95"), ("5", "0"), ("3", "0")):
        found = billing_link._chased(
            None, scope, document, Money.of(Decimal(open_), naira)
        )
        assert found.amount == Decimal(chased)


def test_a_subject_that_is_no_customer_keeps_nothing_back() -> None:
    day = SimpleNamespace()
    assert treatments.kept_back_by(None, uuid.uuid4(), "account-ref", day) == ()


@dataclass(frozen=True)
class _Open:
    document_id: uuid.UUID
    collectible_receivable: Money


def test_d676_money_for_the_rest_counts_as_whole(monkeypatch) -> None:
    naira = currency("NGN")
    monkeypatch.setattr(
        settle,
        "withholding_waiting",
        stand_in(settle.withholding_waiting, lambda *a, **kw: Decimal("5")),
    )
    document = _Open(uuid.uuid4(), Money.of(Decimal("107.50"), naira))
    left = settle._less_kept_back(None, SimpleNamespace(), document)
    assert left.collectible_receivable.amount == Decimal("102.50")
    monkeypatch.setattr(
        settle,
        "withholding_waiting",
        stand_in(settle.withholding_waiting, lambda *a, **kw: Decimal(0)),
    )
    assert settle._less_kept_back(None, SimpleNamespace(), document) is document


def test_d765_money_with_the_tax_pays_all_that_is_open(monkeypatch) -> None:
    naira = currency("NGN")
    monkeypatch.setattr(
        settle,
        "withholding_waiting",
        stand_in(settle.withholding_waiting, lambda *a, **kw: Decimal("5")),
    )
    asked = Money.of(Decimal("102.50"), naira)
    found = settle._with_kept_back(None, SimpleNamespace(), uuid.uuid4(), asked)
    assert found.amount == Decimal("107.50")


@pytest.mark.parametrize(
    ("open_in_books", "waits"),
    [("0", None), ("2.00", "2.00"), ("107.50", "5.00")],
    ids=["voided or credited", "partly credited", "open"],
)
def test_d766_the_list_holds_only_what_is_still_open(
    monkeypatch, open_in_books, waits
) -> None:
    from dotmac_billing import money_checks, service

    row = (uuid.uuid4(), None)
    db = SimpleNamespace(execute=lambda query: SimpleNamespace(all=lambda: [row]))
    monkeypatch.setattr(money_checks, "resolve", lambda *a, **kw: 90)
    monkeypatch.setattr(
        service,
        "withholding_waiting",
        stand_in(service.withholding_waiting, lambda *a, **kw: Decimal("5.00")),
    )
    monkeypatch.setattr(
        money_checks,
        "_open_in_books",
        stand_in(money_checks._open_in_books, lambda *a: Decimal(open_in_books)),
    )
    found = money_checks._certificate_waiting(db, uuid.uuid4())
    assert [str(x.amount) for x in found] == ([] if waits is None else [waits])
