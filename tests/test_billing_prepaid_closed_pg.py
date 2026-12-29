"""A save never leaves a prepaid customer's invoice open (bi_0024).

Refused by the service, and by the database at commit. Made-up figures.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from dotmac_billing import (
    BillingRuleViolation,
    get_document_exposure,
)
from dotmac_billing.service import (
    apply_available_credit,
    deallocate_settlement,
)
from dotmac_billing import models as billing_models
from dotmac_billing.commands import ApplyAvailableCreditCommand, DeallocationCommand
from dotmac_kernel.money import Currency, Money
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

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


@pytest.fixture(scope="module")
def scratch():
    with scratch_database() as urls:
        yield urls


def _account(scratch):
    scope = new_scope(scratch)
    with session(scratch, scope) as db:
        seed_default_terms(db, scope)
        account_id = seed_account(db, scope).id
        db.commit()
    return scope, account_id


def _issue_and_pay(db, scope, account, *, pay: bool):
    invoice = seed_invoice(db, scope, account, net="100.00", issued_at=BASE)
    if pay:
        owed = get_document_exposure(db, scope=scope, document_id=invoice.id)
        apply_available_credit(
            db,
            scope=scope,
            command=ApplyAvailableCreditCommand(
                billing_account_id=account.id,
                document_id=invoice.id,
                amount=owed.collectible_receivable,
                occurred_at=BASE,
                source_ref=f"test:{invoice.id}",
            ),
        )
    return invoice


def test_an_uncovered_prepaid_invoice_is_not_posted(scratch) -> None:
    scope, account_id = _account(scratch)
    with session(scratch, scope) as db:
        account = db.get(billing_models.BillingAccount, account_id)
        with pytest.raises(BillingRuleViolation) as refused:
            _issue_and_pay(db, scope, account, pay=False)
        assert refused.value.code == "prepaid_invoice_not_covered"


def test_the_database_refuses_a_save_that_leaves_it_open(scratch) -> None:
    scope, account_id = _account(scratch)
    deposit(scratch, scope, account_id, "120.00", observed_at=BASE)
    with session(scratch, scope) as db:
        account = db.get(billing_models.BillingAccount, account_id)
        _issue_and_pay(db, scope, account, pay=False)
        with pytest.raises(IntegrityError, match="left open"):
            db.commit()


def test_paid_in_the_same_save_commits_and_nothing_is_taken_back(scratch) -> None:
    scope, account_id = _account(scratch)
    deposit(scratch, scope, account_id, "120.00", observed_at=BASE)
    with session(scratch, scope) as db:
        account = db.get(billing_models.BillingAccount, account_id)
        invoice = _issue_and_pay(db, scope, account, pay=True)
        db.commit()
    with session(scratch, scope) as db:
        rule = db.execute(
            text("SELECT closing_rule FROM mod_billing.documents WHERE id = :i"),
            {"i": invoice.id},
        ).scalar_one()
        assert rule == 1
        allocation = db.execute(
            select(billing_models.AllocationEffect).where(
                billing_models.AllocationEffect.document_id == invoice.id
            )
        ).scalar_one()
        with pytest.raises(BillingRuleViolation) as refused:
            deallocate_settlement(
                db,
                scope=scope,
                command=DeallocationCommand(
                    allocation_id=allocation.id,
                    amount=Money.of("120.00", Currency("NGN", 2)),
                    occurred_at=BASE + timedelta(days=1),
                    source_ref="test:take-back",
                ),
            )
        assert refused.value.code == "prepaid_invoice_would_open"
