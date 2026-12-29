"""The money of one sale, asked by its order and its lines. Figures by hand:
a line is 100.00 and 20.00 tax, so 120.00."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from uuid import uuid4

import pytest
from dotmac_billing import money_back, service
from dotmac_billing.commands import AllocationCommand
from dotmac_billing.sale_money import money_of_sale

from tests import test_billing_isolation as b
from tests.money_flows_fixtures import (
    BASE,
    new_scope,
    scratch_database,
    session,
)
from tests.test_billing_command_repeats_pg import ACTOR, _account, _paid_in, money


@pytest.fixture(scope="module")
def scratch():
    with scratch_database() as urls:
        yield urls


def _charge(db, scope, account, line: str):
    command = replace(
        b._obligation_command(account.id, scope=scope, source_fact_id=line),
        source_system="sales",
        source_kind="sales_order_line",
    )
    return service.accept_rated_obligation(
        db,
        scope=scope,
        command=command,
        accepted_source_kinds=frozenset({"sales_order_line"}),
    )


def _invoice(db, scope, obligation):
    draft = service.create_draft_document(
        db, scope=scope, command=b._draft_command(obligation.id)
    )
    return service.issue_document(
        db, scope=scope, command=b._issue_command(draft.id), numbering=b.NUMBERING
    )


def _pay(db, scope, account, invoice, amount: str):
    payment = _paid_in(db, scope, account, amount)
    service.allocate_settlement(
        db,
        scope=scope,
        command=AllocationCommand(
            payment.id, invoice.id, money(amount), BASE, str(uuid4())
        ),
    )
    return payment


def _said(db, scope, order: str, lines: list[str]):
    found = money_of_sale(
        db,
        scope.tenant_id,
        ("sales", order, lines),
        currency="NGN",
        minor_units=2,
    )
    assert found is not None
    return tuple(
        x.amount for x in (found.charged, found.paid, found.returned, found.set_aside)
    )


def _figures(*values: str):
    return tuple(Decimal(value) for value in values)


def test_paid_straight_on_the_invoice(scratch) -> None:
    scope = new_scope(scratch)
    with session(scratch, scope) as db:
        account = _account(db, scope)
        invoice = _invoice(db, scope, _charge(db, scope, account, "line-1"))
        _pay(db, scope, account, invoice, "120.00")
        assert _said(db, scope, "order-1", ["line-1"]) == _figures(
            "120", "120", "0", "0"
        )


def test_voided_and_billed_again_counts_the_new_one(scratch) -> None:
    scope = new_scope(scratch)
    with session(scratch, scope) as db:
        account = _account(db, scope)
        first = _invoice(db, scope, _charge(db, scope, account, "line-2"))
        money_back.void_invoice(
            db,
            scope=scope,
            document_id=first.id,
            actor_ref=ACTOR,
            occurred_at=BASE,
            source_ref=str(uuid4()),
        )
        assert _said(db, scope, "order-2", ["line-2"]) == _figures("0", "0", "0", "0")
        _invoice(db, scope, _charge(db, scope, account, "line-2b"))
        assert _said(db, scope, "order-2", ["line-2", "line-2b"]) == _figures(
            "120", "0", "0", "0"
        )


def test_credited(scratch) -> None:
    scope = new_scope(scratch)
    with session(scratch, scope) as db:
        account = _account(db, scope)
        invoice = _invoice(db, scope, _charge(db, scope, account, "line-3"))
        money_back.credit_invoice(
            db,
            scope=scope,
            invoice_id=invoice.id,
            total=money("60.00"),
            occurred_at=BASE,
            source_ref=str(uuid4()),
            reason="made up",
            actor_ref=ACTOR,
            numbering=b.NUMBERING,
        )
        assert _said(db, scope, "order-3", ["line-3"]) == _figures(
            "120", "0", "60", "0"
        )


def test_an_invoice_that_asks_for_something_else_is_not_known(scratch) -> None:
    scope = new_scope(scratch)
    with session(scratch, scope) as db:
        account = _account(db, scope)
        rows = [_charge(db, scope, account, line) for line in ("line-4", "other")]
        draft = service.create_multi_line_draft_document(
            db, scope=scope, command=b._multiline_command(account.id, rows)
        )
        service.issue_document(
            db, scope=scope, command=b._issue_command(draft.id), numbering=b.NUMBERING
        )
        assert (
            money_of_sale(
                db,
                scope.tenant_id,
                ("sales", "order-4", ["line-4"]),
                currency="NGN",
                minor_units=2,
            )
            is None
        )
        assert _said(db, scope, "order-4", ["line-4", "other"]) == _figures(
            "240", "0", "0", "0"
        )
