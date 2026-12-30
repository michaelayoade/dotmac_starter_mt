"""Voiding an invoice that bills a period says whether it is billed again, and
the answer goes to whoever asked the charge. Made-up figures."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from dotmac_billing import money_back, service
from dotmac_billing.commands import AllocationCommand
from dotmac_billing.errors import BillingRuleViolation
from dotmac_billing.money_buttons import _periods_answered, _void, _void_works
from dotmac_billing.month import _NotBilled
from dotmac_kernel import commands as road
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.testing.stand_ins import stand_in

from tests import test_billing_isolation as billing
from tests.money_flows_fixtures import (
    BASE,
    new_scope,
    scratch_database,
    seed_default_terms,
    session,
    unrestricted,
)
from tests.test_billing_actions_month_pg import _ctx
from tests.test_billing_command_repeats_pg import (
    _account,
    _invoice,
    _paid_in,
    money,
)


@pytest.fixture(scope="module")
def scratch():
    with scratch_database() as urls:
        yield urls


@pytest.fixture(autouse=True)
def everyone_may(monkeypatch):
    monkeypatch.setattr(road, "_permitted", lambda *args: True)


def _owner(monkeypatch, answer):
    told = []

    def tell(db, tenant_id, key, again, actor, why):
        told.append((key, again, why))
        return answer

    monkeypatch.setattr(money_back, "VOID_ANSWERS", [tell])
    return told


def test_there_is_no_default_answer(scratch) -> None:
    scope = new_scope(scratch)
    with session(scratch, scope) as db:
        invoice = _invoice(db, scope)
        for said in ({}, {"again": "maybe"}):
            with pytest.raises(ActionRefused):
                _periods_answered(_ctx(db, scope), invoice.id, said)


@pytest.mark.parametrize("again", ["yes", "no"])
def test_the_answer_goes_to_the_owner_of_the_charge(
    scratch, monkeypatch, again
) -> None:
    told = _owner(monkeypatch, True)
    scope = new_scope(scratch)
    with session(scratch, scope) as db:
        invoice = _invoice(db, scope)
        values = {"why": "made up", "again": again}
        _void_works(_ctx(db, scope), str(invoice.id), values)
        assert told == []  # only shown
        _void(_ctx(db, scope), invoice.id, values)
        ((key, said, why),) = told
        assert len(key) == 4 and said is (again == "yes") and why == "made up"


@pytest.mark.parametrize(
    ("answer", "again", "refused"),
    [
        (False, "yes", True),  # nobody would bill it
        (False, "no", False),
        (None, "no", True),  # it can't be held off the next run yet
        (None, "yes", True),
    ],
)
def test_what_nobody_can_keep_is_not_promised(
    scratch, monkeypatch, answer, again, refused
) -> None:
    _owner(monkeypatch, answer)
    scope = new_scope(scratch)
    with session(scratch, scope) as db:
        invoice = _invoice(db, scope)
        values = {"why": "made up", "again": again}
        if refused:
            with pytest.raises(ActionRefused):
                _void(_ctx(db, scope), invoice.id, values)
        else:
            _void(_ctx(db, scope), invoice.id, values)


def _paid_prepaid(db, scope):
    seed_default_terms(db, scope, contract_type="prepaid")
    account = _account(db, scope)
    payment = _paid_in(db, scope, account)
    invoice = _invoice(db, scope, account)
    service.allocate_settlement(
        db,
        scope=scope,
        command=AllocationCommand(
            payment.id, invoice.id, money("120.00"), BASE, str(uuid4())
        ),
    )
    return account, invoice


def test_a_paid_prepaid_periods_money_is_unused_again(scratch, monkeypatch) -> None:
    _owner(monkeypatch, True)
    scope = new_scope(scratch)
    with session(scratch, scope) as db:
        account, invoice = _paid_prepaid(db, scope)
        _void(_ctx(db, scope), invoice.id, {"why": "made up", "again": "yes"})
        assert service._document_allocated(
            db, scope=scope, document_id=invoice.id
        ) == Decimal(0)
        db.commit()
    assert unrestricted(scratch, scope, account.id) == Decimal("120")


def test_a_line_that_bills_no_period_needs_a_credit_note(scratch, monkeypatch) -> None:
    _owner(monkeypatch, True)
    # a second line with no period, such as a router
    monkeypatch.setattr(
        money_back, "_line_count", stand_in(money_back._line_count, lambda *args: 2)
    )
    scope = new_scope(scratch)
    with session(scratch, scope) as db:
        _, invoice = _paid_prepaid(db, scope)
        values = {"why": "made up", "again": "yes"}
        with pytest.raises(ActionRefused):
            _void(_ctx(db, scope), invoice.id, values)
        with pytest.raises(BillingRuleViolation, match="credit note"):
            money_back.void_invoice(
                db,
                scope=scope,
                document_id=invoice.id,
                actor_ref="test",
                occurred_at=BASE,
                source_ref=str(uuid4()),
                billed_again=True,
            )


def test_money_on_it_and_not_billed_again_needs_a_credit_note(
    scratch, monkeypatch
) -> None:
    _owner(monkeypatch, True)
    scope = new_scope(scratch)
    with session(scratch, scope) as db:
        _, invoice = _paid_prepaid(db, scope)
        values = {"why": "made up", "again": "no"}
        for ask in (
            lambda: _void_works(_ctx(db, scope), str(invoice.id), values),
            lambda: _void(_ctx(db, scope), invoice.id, values),
        ):
            with pytest.raises(ActionRefused):
                ask()
        # the command refuses too, not only the screen
        with pytest.raises(BillingRuleViolation, match="credit note"):
            money_back.void_invoice(
                db,
                scope=scope,
                document_id=invoice.id,
                actor_ref="test",
                occurred_at=BASE,
                source_ref=str(uuid4()),
            )


def test_an_unpaid_invoice_not_billed_again_stands_on_the_months_list(
    scratch, monkeypatch
) -> None:
    _owner(monkeypatch, True)
    scope = new_scope(scratch)
    with session(scratch, scope) as db:
        invoice = _invoice(db, scope)
        _void(_ctx(db, scope), invoice.id, {"why": "made up", "again": "no"})
        ((said, _, ident),) = _NotBilled().open_in(
            db, scope.tenant_id, date(2000, 1, 1), date(2100, 1, 1)
        )
        assert ident == str(invoice.id) and "not billed again" in said


def test_no_void_of_the_rest_while_a_credit_note_stands(scratch, monkeypatch) -> None:
    """120.00 invoiced, 20.00 credited: the void is refused, 100.00 stays open
    and a credit note for that rest closes it."""
    _owner(monkeypatch, True)
    scope = new_scope(scratch)
    with session(scratch, scope) as db:
        invoice = _invoice(db, scope)

        def credit(amount: str) -> None:
            money_back.credit_invoice(
                db,
                scope=scope,
                invoice_id=invoice.id,
                total=money(amount),
                occurred_at=BASE,
                source_ref=str(uuid4()),
                reason="made up",
                actor_ref="test",
                numbering=billing.NUMBERING,
            )

        def open_now() -> Decimal:
            return service._document_outstanding(db, scope=scope, document=invoice)

        credit("20.00")
        with pytest.raises(BillingRuleViolation, match="credit notes"):
            money_back.void_invoice(
                db,
                scope=scope,
                document_id=invoice.id,
                actor_ref="test",
                occurred_at=BASE,
                source_ref=str(uuid4()),
            )
        assert open_now() == Decimal("100")
        credit("100.00")
        assert open_now() == Decimal(0)
