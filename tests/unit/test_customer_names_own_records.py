"""A customer names one of their own services or invoices on a new ticket."""

from __future__ import annotations

import inspect
from contextlib import nullcontext
from types import SimpleNamespace
from uuid import uuid4

import pytest
import sqlalchemy as sa
from dotmac_billing import account_pages  # noqa: F401 - the account's kind
from dotmac_billing.invoice_page import INVOICE
from dotmac_kernel import doctype_resource
from dotmac_kernel.doctype import reference
from dotmac_kernel.doctype_resource import _same_account
from dotmac_kernel.lists import FieldErrors
from dotmac_kernel.web_surfaces import CUSTOMER
from dotmac_ticketing.screens.tickets import TICKETS


def test_both_may_be_given_and_neither_is_required() -> None:
    (said,) = [s for s in TICKETS.model.__kind__.shown if s.audience == CUSTOMER]
    for name in ("service_id", "invoice_id"):
        assert name in said.creates
        assert not TICKETS.own_asked[name][0].required


def test_a_customer_is_shown_issued_invoices_only() -> None:
    (said,) = [s for s in INVOICE.model.__kind__.shown if s.audience == CUSTOMER]
    assert dict(said.only)["lifecycle"] == ("issued",)


def test_an_invoice_on_another_customers_billing_account_is_refused(
    monkeypatch,
) -> None:
    mine, account, other = uuid4(), uuid4(), uuid4()
    held = {"billing_invoice": ("billing_account", account)}
    monkeypatch.setattr(
        doctype_resource,
        "_account_at",
        lambda _ctx, kind, *_: held.get(kind.code, ("customer", other)),
    )
    with pytest.raises(FieldErrors):
        _same_account(
            SimpleNamespace(audience=CUSTOMER),
            TICKETS,
            ("customer", mine),
            {"invoice_id": uuid4()},
        )


@pytest.mark.parametrize("name", ["service_id", "invoice_id"])
def test_a_record_of_another_of_their_accounts_is_refused(monkeypatch, name) -> None:
    mine, other = uuid4(), uuid4()
    monkeypatch.setattr(doctype_resource, "_account_at", lambda *_: ("customer", other))
    ctx = SimpleNamespace(audience=CUSTOMER)
    with pytest.raises(FieldErrors):
        _same_account(ctx, TICKETS, ("customer", mine), {name: uuid4()})


def _db(*held):
    """A database that answers each look at a record's owner in turn."""
    answers = iter(held)
    return SimpleNamespace(
        execute=lambda _query: SimpleNamespace(scalar_one_or_none=lambda: next(answers))
    )


@pytest.mark.parametrize("own", [True, False])
def test_an_invoice_is_followed_to_its_account_and_customer(own) -> None:
    """The real walk: invoice, billing account, customer. One account of theirs
    passes; an invoice of their other one is refused."""
    mine, other = uuid4(), uuid4()
    ctx = SimpleNamespace(
        audience=CUSTOMER,
        tenant_id=uuid4(),
        db=_db(uuid4(), mine if own else other),
    )
    with nullcontext() if own else pytest.raises(FieldErrors):
        _same_account(ctx, TICKETS, ("customer", mine), {"invoice_id": uuid4()})


def test_an_optional_reference_says_whose_a_record_is() -> None:
    customer = uuid4()
    said = reference("Customer", why="the module may be off", of="customers.customer")
    table = sa.Table(
        "optional_owner",
        sa.MetaData(),
        sa.Column("tenant_id", sa.Uuid),
        sa.Column("id", sa.Uuid),
        sa.Column("customer_id", sa.Uuid, info=said.column.info),
    )
    kind = SimpleNamespace(
        code="account",
        parent=None,
        shown=(SimpleNamespace(audience=CUSTOMER, account="customer_id"),),
    )
    ctx = SimpleNamespace(audience=CUSTOMER, tenant_id=uuid4(), db=_db(customer))
    found = doctype_resource._account_at(ctx, kind, table, uuid4())
    assert found == ("customer", customer)


def test_a_new_record_is_checked_once() -> None:
    assert "_same_account(" not in inspect.getsource(doctype_resource.create_own)


@pytest.mark.parametrize("own", [True, False])
def test_an_account_shown_by_its_own_id_is_followed_to_its_customer(own) -> None:
    """Two customers of one person: an arrangement for one can't name the
    account of the other."""
    mine, other = uuid4(), uuid4()
    said = reference(
        "Billing account", why="billing keeps it", of="billing.billing_account"
    )
    table = sa.Table(
        "asks_about_an_account",
        sa.MetaData(),
        sa.Column("billing_account_id", sa.Uuid, info=said.column.info),
    )
    item = SimpleNamespace(model=SimpleNamespace(__table__=table))
    ctx = SimpleNamespace(
        audience=CUSTOMER, tenant_id=uuid4(), db=_db(mine if own else other)
    )
    with nullcontext() if own else pytest.raises(FieldErrors):
        _same_account(ctx, item, ("customer", mine), {"billing_account_id": uuid4()})
