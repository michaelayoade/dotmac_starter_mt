"""Paying credit back in billing's books: asked, then paid. Made-up figures."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from dotmac_billing import (
    credit_waits,
    customers_link,
    holds,
    models,
    pay_back,
    service,
    tax_back,
)
from dotmac_billing.commands import ApplyAvailableCreditCommand
from dotmac_billing.document_queries import list_open_receivable_documents, still_to_pay
from dotmac_billing.errors import BillingRuleViolation
from dotmac_billing.money_back import give_money_back
from dotmac_customers.timeline import Account

from tests import test_billing_isolation as b
from tests.money_flows_fixtures import (
    BASE,
    deposit,
    new_scope,
    scratch_database,
    seed_account,
    seed_default_terms,
    seed_invoice,
    session,
)

LATER = datetime.now(UTC) + timedelta(days=90)


@pytest.fixture(scope="module")
def scratch():
    with scratch_database() as urls:
        yield urls


def _world(scratch):
    scope = new_scope(scratch)
    with session(scratch, scope) as db:
        seed_default_terms(db, scope)
        account = seed_account(db, scope).id
        db.commit()
    cash = deposit(scratch, scope, account, "40.00")
    return scope, account, cash.settlement_id


def _ask(db, scope, account, settlement_id, amount="30.00"):
    return pay_back.ask(
        db,
        scope,
        pay_back.AskPayBack(
            billing_account_id=account,
            settlement_id=settlement_id,
            amount=b._money(amount),
            request_ref="request-1",
            occurred_at=BASE,
            source_ref=str(uuid4()),
            reason="asked",
            actor_ref="person",
        ),
        numbering=b.NUMBERING,
    ).id


def _paid(db, scope, account, asked):
    return pay_back.paid(
        db,
        scope,
        pay_back.PayBackSent(
            billing_account_id=account,
            asked_group_id=asked,
            cash_ref="1010",
            occurred_at=BASE,
            source_ref=str(uuid4()),
        ),
    ).id


def _cancel(db, scope, account, asked):
    pay_back.cancel(
        db,
        scope,
        pay_back.CancelPayBack(
            billing_account_id=account,
            asked_group_id=asked,
            occurred_at=BASE,
            source_ref=str(uuid4()),
        ),
    )


def _free(db, scope, account) -> Decimal:
    return holds.free_money(db, scope=scope, account_id=account)


def test_asked_credit_is_gone_at_once_and_paid_only_once(scratch) -> None:
    scope, account, settlement_id = _world(scratch)
    with session(scratch, scope) as db:
        asked = _ask(db, scope, account, settlement_id)
        assert _free(db, scope, account) == Decimal("10")
        assert pay_back.standing_paid(db, scope, asked) is None
        _paid(db, scope, account, asked)
        assert pay_back.standing_paid(db, scope, asked) is not None
        for again in (_paid, _cancel):
            with pytest.raises(BillingRuleViolation) as caught:
                again(db, scope, account, asked)
            assert caught.value.code == "billing.pay_back_paid"


def test_returned_is_owed_again_and_cancelled_is_credit_again(scratch) -> None:
    scope, account, settlement_id = _world(scratch)
    with session(scratch, scope) as db:
        asked = _ask(db, scope, account, settlement_id)
        sent = _paid(db, scope, account, asked)
        pay_back.returned(
            db,
            scope,
            pay_back.PayBackReturned(
                billing_account_id=account,
                paid_group_id=sent,
                occurred_at=BASE,
                source_ref=str(uuid4()),
            ),
        )
        assert pay_back.standing_paid(db, scope, asked) is None
        assert _free(db, scope, account) == Decimal("10")
        _cancel(db, scope, account, asked)
        assert _free(db, scope, account) == Decimal("40")
        with pytest.raises(BillingRuleViolation) as caught:
            _paid(db, scope, account, asked)
        assert caught.value.code == "billing.pay_back_cancelled"


def test_a_bounce_stops_what_was_asked_and_says_so(scratch, monkeypatch) -> None:
    scope, account, settlement_id = _world(scratch)
    told: list[str] = []
    monkeypatch.setattr(
        pay_back, "ON_WITHDRAWN", [lambda db, tenant, ref, settlement: told.append(ref)]
    )
    with session(scratch, scope) as db:
        asked = _ask(db, scope, account, settlement_id)
        give_money_back(
            db,
            scope=scope,
            settlement_id=settlement_id,
            amount=b._money("40.00"),
            occurred_at=BASE,
            source_ref=str(uuid4()),
            reason="the bank took it back",
            actor_ref="person",
            numbering=b.NUMBERING,
            never_came_in=True,
        )
        assert told == ["request-1"]
        assert pay_back.reversed_already(db, scope, asked)
        assert _free(db, scope, account) == 0


def _customers_account(scratch):
    """(scope, customer, account), the account a customer's."""
    scope = new_scope(scratch)
    customer = uuid4()
    with session(scratch, scope) as db:
        seed_default_terms(db, scope)
        account = service.create_billing_account(
            db,
            scope=scope,
            external_account_ref=f"customer-{customer}",
            currency="NGN",
            minor_units=2,
            customer_id=customer,
        ).id
        db.commit()
    return scope, customer, account


def _timeline_world(scratch):
    """As `_world`, for a customer: (scope, customer, account, payment)."""
    scope, customer, account = _customers_account(scratch)
    cash = deposit(scratch, scope, account, "40.00")
    return scope, customer, account, cash.settlement_id


def _lines(db, scope, source, customer):
    of = Account(scope.tenant_id, customer, None)
    return [(m.badge, m.text) for m in source.moments(db, of, 10, 0)]


def test_the_timeline_says_money_paid_back_only_while_it_is_gone(scratch) -> None:
    scope, customer, account, settlement_id = _timeline_world(scratch)
    back = customers_link.MONEY_BACK
    with session(scratch, scope) as db:
        asked = _ask(db, scope, account, settlement_id)
        assert _lines(db, scope, back, customer) == []  # nothing has been sent
        sent = _paid(db, scope, account, asked)
        assert _lines(db, scope, back, customer) == [("Paid back", "NGN 30.00")]
        pay_back.returned(
            db,
            scope,
            pay_back.PayBackReturned(
                billing_account_id=account,
                paid_group_id=sent,
                occurred_at=BASE,
                source_ref=str(uuid4()),
            ),
        )
        assert _lines(db, scope, back, customer) == []


@pytest.mark.parametrize(
    ("never_came_in", "said"),
    [(False, [("Given back", "NGN 40.00")]), (True, [])],
)
def test_the_timeline_says_money_given_back_and_not_a_bounce_twice(
    scratch, never_came_in, said
) -> None:
    scope, customer, _, settlement_id = _timeline_world(scratch)
    with session(scratch, scope) as db:
        give_money_back(
            db,
            scope=scope,
            settlement_id=settlement_id,
            amount=b._money("40.00"),
            occurred_at=BASE,
            source_ref=str(uuid4()),
            reason="made up",
            actor_ref="person",
            numbering=b.NUMBERING,
            never_came_in=never_came_in,
        )
        assert _lines(db, scope, customers_link.MONEY_BACK, customer) == said


def test_the_timeline_says_an_invoice_was_voided(scratch) -> None:
    scope, customer, account = _customers_account(scratch)
    with session(scratch, scope) as db:
        owner = db.get(models.BillingAccount, account)
        invoice = seed_invoice(db, scope, owner)
        assert _lines(db, scope, customers_link.VOIDED, customer) == []
        service.void_document(
            db,
            scope=scope,
            document_id=invoice.id,
            actor_ref="person",
            occurred_at=BASE,
            source_ref=str(uuid4()),
        )
        ((badge, text),) = _lines(db, scope, customers_link.VOIDED, customer)
        assert badge == "Invoice voided"
        assert text.endswith("NGN 120.00")


def test_money_paid_online_waits_before_it_can_go_back(scratch) -> None:
    scope, account, _ = _world(scratch)
    with session(scratch, scope) as db:
        soon = pay_back.payable(
            db,
            scope=scope,
            account_id=account,
            cleared_before=datetime.now(UTC) - timedelta(days=60),
        )
        later = pay_back.payable(
            db, scope=scope, account_id=account, cleared_before=LATER
        )
    assert soon.payments == ()
    assert soon.too_new == Decimal("40")
    assert [p.free for p in later.payments] == [Decimal("40")]


def test_no_more_goes_back_than_is_left_after_what_is_owed(scratch) -> None:
    scope, account, _ = _world(scratch)
    with session(scratch, scope) as db:
        owner = db.get(models.BillingAccount, account)
        seed_invoice(db, scope, owner, net="25.00", issued_at=BASE)  # 30.00
        found = pay_back.payable(
            db, scope=scope, account_id=account, cleared_before=LATER
        )
    assert found.ceiling == Decimal("10")


def test_no_money_goes_on_an_invoice_that_waits_to_be_credited(
    scratch, monkeypatch
) -> None:
    scope, account, _ = _world(scratch)
    monkeypatch.setattr(tax_back, "register_missing", lambda db, sc, invoice: True)
    with session(scratch, scope) as db:
        owner = db.get(models.BillingAccount, account)
        waiting = seed_invoice(db, scope, owner, net="10.00", issued_at=BASE)
        later = seed_invoice(db, scope, owner, net="10.00", issued_at=BASE)
        assert credit_waits.kept(
            db,
            scope=scope,
            invoice=waiting,
            amount=Decimal("12.00"),
            reason="bounced",
            source_ref=str(uuid4()),
            at=BASE,
        )

        def put(invoice):
            service.apply_available_credit(
                db,
                scope=scope,
                command=ApplyAvailableCreditCommand(
                    billing_account_id=account,
                    document_id=invoice.id,
                    amount=b._money("12.00"),
                    occurred_at=BASE,
                    source_ref=str(uuid4()),
                ),
            )

        with pytest.raises(BillingRuleViolation) as caught:
            put(waiting)
        assert caught.value.code == "credit_exceeds_non_withholding_room"
        put(later)

        assert still_to_pay(db, scope=scope, document_id=waiting.id).amount == 0


def test_an_invoice_with_part_waiting_owes_the_rest(scratch, monkeypatch) -> None:
    scope, account, _ = _world(scratch)
    monkeypatch.setattr(tax_back, "register_missing", lambda db, sc, invoice: True)
    with session(scratch, scope) as db:
        owner = db.get(models.BillingAccount, account)
        invoice = seed_invoice(db, scope, owner, net="10.00", issued_at=BASE)
        assert credit_waits.kept(
            db,
            scope=scope,
            invoice=invoice,
            amount=Decimal("4.00"),
            reason="bounced",
            source_ref=str(uuid4()),
            at=BASE,
        )
        rest = invoice.grand_total - Decimal("4.00")

        assert still_to_pay(db, scope=scope, document_id=invoice.id).amount == rest
        listed = list_open_receivable_documents(
            db, scope=scope, account=account, currency=b._money("1.00").currency
        )
        assert [e.collectible_receivable.amount for e in listed.entries] == [rest]

        service.apply_available_credit(
            db,
            scope=scope,
            command=ApplyAvailableCreditCommand(
                billing_account_id=account,
                document_id=invoice.id,
                amount=b._money(str(rest)),
                occurred_at=BASE,
                source_ref=str(uuid4()),
            ),
        )
        assert still_to_pay(db, scope=scope, document_id=invoice.id).amount == 0
