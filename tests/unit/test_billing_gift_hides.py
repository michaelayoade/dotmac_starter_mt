"""What an account given without its earlier invoices keeps back (BA2, BA6).
Not run yet."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import dotmac_billing.account_holder as account_holder
import dotmac_billing.account_pages as account_pages
import dotmac_billing.papers as papers
import dotmac_money_flows.settle as settle
import pytest
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_kernel.web_surfaces import CUSTOMER, STAFF


@pytest.mark.parametrize(
    ("audience", "hidden", "expected"),
    [
        (STAFF, True, "150.00"),
        (CUSTOMER, False, "150.00"),
        (CUSTOMER, True, "50.00"),  # only what the shown invoices still ask
    ],
)
def test_what_a_customer_is_told_is_still_owed(
    monkeypatch, audience, hidden, expected
) -> None:
    account_id = uuid4()
    monkeypatch.setattr(
        account_pages, "_balance", lambda lane: lambda *a: {account_id: "150.00"}
    )
    monkeypatch.setattr(
        account_pages,
        "invoices_kept_from_customer",
        stand_in(
            account_pages.invoices_kept_from_customer,
            lambda *a: frozenset({uuid4()} if hidden else ()),
        ),
    )
    monkeypatch.setattr(
        account_pages,
        "shown_owed",
        stand_in(account_pages.shown_owed, lambda *a: Decimal(50)),
    )
    db = SimpleNamespace(get=lambda *a: SimpleNamespace(minor_units=2))
    said = account_pages._owed(
        db,
        SimpleNamespace(tenant_id=uuid4()),
        [account_id],
        SimpleNamespace(audience=audience),
    )
    assert said == {account_id: expected}


@pytest.mark.parametrize(("prepared", "refused"), [(None, False), (uuid4(), True)])
def test_no_gift_while_a_document_is_prepared(monkeypatch, prepared, refused) -> None:
    customer = uuid4()
    monkeypatch.setattr(
        account_holder,
        "customer_names",
        stand_in(
            account_holder.customer_names, lambda *a: {customer: ("Made Up", "1")}
        ),
    )
    monkeypatch.setattr(account_holder, "resolve", lambda *a, **k: True)
    found = iter([None, prepared])
    db = SimpleNamespace(scalar=lambda statement: next(found))
    account = SimpleNamespace(id=uuid4(), customer_id=None)
    said = account_holder.refusal(db, uuid4(), account, customer)
    assert bool(said) == refused


@pytest.mark.parametrize(("hidden", "kept"), [(False, 2), (True, 1)])
def test_money_goes_by_itself_only_to_shown_invoices(monkeypatch, hidden, kept) -> None:
    """D-825."""
    old, own = (
        SimpleNamespace(document_id=uuid4()),
        SimpleNamespace(document_id=uuid4()),
    )
    monkeypatch.setattr(
        settle,
        "invoices_kept_from_customer",
        stand_in(
            settle.invoices_kept_from_customer,
            lambda *a: frozenset({old.document_id} if hidden else ()),
        ),
    )
    scope = SimpleNamespace(tenant_id=uuid4())
    assert settle._shown(None, scope, uuid4(), [old, own])[-kept:] == [old, own][-kept:]
    assert len(settle._shown(None, scope, uuid4(), [old, own])) == kept


def _statement(lines, *, opening: str, closing: str, watermark: int):
    def balances(owed: str, credit: str = "0"):
        return SimpleNamespace(
            receivable=SimpleNamespace(amount=Decimal(owed)),
            available_credit=SimpleNamespace(amount=Decimal(credit)),
            prepaid_funding=SimpleNamespace(amount=Decimal(0)),
        )

    return SimpleNamespace(
        watermark_version=watermark,
        opening=balances(opening),
        closing=balances(closing),
        lines=[
            SimpleNamespace(
                source_version=version,
                group_kind=kind,
                occurred_at=datetime(2026, 1, version, tzinfo=UTC),
                delta=balances(owed, credit),
            )
            for version, kind, owed, credit in lines
        ],
    )


def test_a_write_off_of_a_hidden_invoice_is_not_on_the_statement() -> None:
    """D-850: 30,000 hidden and written off; the reader's own invoice of 100."""
    statement = _statement(
        [(2, "invoice_issued", "100", "0"), (3, "write_off", "-30000", "0")],
        opening="30000",
        closing="100",
        watermark=3,
    )
    held = {1: Decimal(30000), 2: Decimal(30000), 3: Decimal(0)}
    opening, closing, lines = papers._as_the_customer_sees(
        statement, held, [], 2, day=datetime.date
    )
    assert (opening, closing) == (Decimal(0), Decimal(100))
    assert [line["owed"] for line in lines] == ["100.00"]


def test_money_put_on_a_hidden_invoice_is_one_line_and_it_adds_up() -> None:
    statement = _statement(
        [(2, "settlement_allocated", "-20000", "-20000")],
        opening="30000",
        closing="10000",
        watermark=3,
    )
    # booked after the statement's days: 4,000 more on the hidden invoice
    held = {1: Decimal(30000), 2: Decimal(10000), 3: Decimal(6000)}
    opening, closing, lines = papers._as_the_customer_sees(
        statement, held, [3], 2, day=datetime.date
    )
    assert (opening, closing) == (Decimal(0), Decimal(0))
    assert lines[0]["entry"] == "put on an earlier invoice"
    assert (Decimal(lines[0]["owed"]), Decimal(lines[0]["credit"])) == (0, -20000)
