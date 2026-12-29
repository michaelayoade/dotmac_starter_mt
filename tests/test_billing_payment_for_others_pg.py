"""One payment passed on to another customer, on a real database: the pair, two
payers at once for one invoice, and the bounce. Made-up figures."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from threading import Barrier
from uuid import uuid4

import pytest
import sqlalchemy as sa
from dotmac_billing import holds, money_back, money_checks, passing, service
from dotmac_billing.errors import BillingRuleViolation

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

NOW = datetime.now(UTC)


@pytest.fixture(scope="module")
def scratch():
    with scratch_database() as urls:
        yield urls


def _world(scratch, payers: int = 1, contract_type: str = "postpaid"):
    """A customer with one 120.00 invoice, and payers each holding 200.00."""
    scope = new_scope(scratch)
    with session(scratch, scope) as db:
        seed_default_terms(db, scope, contract_type=contract_type)
        theirs = seed_account(db, scope)
        invoice = seed_invoice(db, scope, theirs, issued_at=BASE).id
        owners = [seed_account(db, scope).id for _ in range(payers)]
        theirs = theirs.id
        db.commit()
    paid = [deposit(scratch, scope, one, "200.00").settlement_id for one in owners]
    return scope, theirs, invoice, list(zip(owners, paid, strict=True))


def _pass_on(db, scope, payer, theirs, invoice, line: str, *, at=None):
    return passing.pass_on(
        db,
        scope,
        passing.PassOn(
            billing_account_id=payer,
            to_account_id=theirs,
            document_id=invoice,
            amount=b._money("120.00"),
            line_ref=line,
            occurred_at=at or NOW,
        ),
    )


def _open(db, scope, invoice):
    document = db.get(service.models.BillingDocument, invoice)
    return service._document_outstanding(db, scope=scope, document=document)


def _differences(db, scope):
    """What the nightly check finds between what was passed on and the parts."""
    check = next(
        c for c in money_checks.CHECKS if c.code == "billing.passed_on_is_held_by_parts"
    )
    return check.find(db, scope.tenant_id)


def _used(db, scope, settlement_id):
    return service._settlement_used(db, scope=scope, settlement_id=settlement_id)


def test_the_payers_money_pays_the_invoice_and_can_be_taken_back(scratch) -> None:
    scope, theirs, invoice, [(payer, paid)] = _world(scratch)
    with session(scratch, scope) as db:
        _pass_on(db, scope, payer, theirs, invoice, "line-1")
        assert _open(db, scope, invoice) == 0
        assert _used(db, scope, paid) == 120
        assert not _differences(db, scope)
        passing.take_part_back(
            db,
            scope,
            passing.TakePartBack(
                billing_account_id=payer,
                line_ref="line-1",
                occurred_at=NOW,
                source_ref="back-1",
                reason="made up",
            ),
        )
        assert _open(db, scope, invoice) == 120
        assert _used(db, scope, paid) == 0
        assert not _differences(db, scope)


def test_two_payers_at_once_never_pay_an_invoice_twice(scratch) -> None:
    scope, theirs, invoice, payers = _world(scratch, payers=2)
    together = Barrier(2)

    def one(number: int) -> str:
        with session(scratch, scope) as db:
            together.wait(timeout=30)
            try:
                _pass_on(db, scope, payers[number][0], theirs, invoice, f"l{number}")
            except BillingRuleViolation as refused:
                db.rollback()
                return refused.code
            db.commit()
            return "paid"

    # the outer session keeps the rights installed while the two threads run
    with session(scratch, scope), ThreadPoolExecutor(2) as pool:
        said = sorted(pool.map(one, range(2)))
    assert said == ["paid", "part_not_open"]
    with session(scratch, scope) as db:
        assert _open(db, scope, invoice) == 0
        assert sorted(_used(db, scope, paid) for _, paid in payers) == [0, 120]


def test_a_bounced_payment_takes_its_part_back_first(scratch) -> None:
    scope, theirs, invoice, [(payer, paid)] = _world(scratch)
    with session(scratch, scope) as db:
        _pass_on(db, scope, payer, theirs, invoice, "line-1")
        money_back.give_money_back(
            db,
            scope=scope,
            settlement_id=paid,
            amount=b._money("200.00"),
            occurred_at=NOW,
            source_ref=str(uuid4()),
            reason="made up",
            actor_ref="test",
            numbering=b.NUMBERING,
            never_came_in=True,
            may_free_set_aside=True,
        )
        assert _open(db, scope, invoice) == 120
        owner = db.get(service.models.BillingAccount, theirs)
        assert owner is not None
        part = db.scalar(
            sa.select(service.models.ConfirmedSettlement).where(
                service.models.ConfirmedSettlement.passed_from_settlement_id == paid
            )
        )
        assert not passing._stands(db, scope, part)
        assert not _differences(db, scope)


def test_a_bounce_charges_a_prepaid_customer_what_was_used(scratch) -> None:
    """Paid ahead, the invoice is for what the customer has had: after the bounce
    the part no longer stands and nothing is open on the invoice."""
    scope, theirs, invoice, [(payer, paid)] = _world(scratch, contract_type="prepaid")
    with session(scratch, scope) as db:
        # the default terms are in force at BASE, so they are prepaid then
        assert service._is_prepaid(db, scope=scope, account_id=theirs, at=BASE)
        _pass_on(db, scope, payer, theirs, invoice, "line-1", at=BASE)
        money_back.give_money_back(
            db,
            scope=scope,
            settlement_id=paid,
            amount=b._money("200.00"),
            occurred_at=BASE,
            source_ref=str(uuid4()),
            reason="made up",
            actor_ref="test",
            numbering=b.NUMBERING,
            never_came_in=True,
            may_free_set_aside=True,
        )
        assert _open(db, scope, invoice) == 0
        part = db.scalar(
            sa.select(service.models.ConfirmedSettlement).where(
                service.models.ConfirmedSettlement.passed_from_settlement_id == paid
            )
        )
        assert not passing._stands(db, scope, part)
        assert not _differences(db, scope)


def test_one_payment_bounced_twice_takes_the_part_back_once(scratch) -> None:
    scope, theirs, invoice, [(payer, paid)] = _world(scratch)
    with session(scratch, scope) as db:
        _pass_on(db, scope, payer, theirs, invoice, "line-1")
        for amount in ("30.00", "120.00"):
            money_back.give_money_back(
                db,
                scope=scope,
                settlement_id=paid,
                amount=b._money(amount),
                occurred_at=NOW,
                source_ref=str(uuid4()),
                reason="made up",
                actor_ref="test",
                numbering=b.NUMBERING,
                never_came_in=True,
                may_free_set_aside=True,
            )
            assert not passing.standing_parts(db, scope, paid)
            assert not _differences(db, scope)


def test_what_a_credit_frees_on_a_part_pays_no_other_bill(scratch) -> None:
    scope, theirs, invoice, [(payer, _paid)] = _world(scratch)
    with session(scratch, scope) as db:
        _pass_on(db, scope, payer, theirs, invoice, "line-1")
        money_back.credit_invoice(
            db,
            scope=scope,
            invoice_id=invoice,
            total=b._money("120.00"),
            occurred_at=NOW,
            source_ref="credit-1",
            reason="made up",
            actor_ref="made-up",
            numbering=b.NUMBERING,
        )
        assert passing.unused_on_parts(db, scope, theirs) == 120
        assert holds.free_money(db, scope=scope, account_id=theirs) == 0


def _part(db, scope, paid):
    seen = service.models.ConfirmedSettlement
    return db.scalar(sa.select(seen).where(seen.passed_from_settlement_id == paid))


def _credit(db, scope, invoice, total: str, ref: str) -> None:
    money_back.credit_invoice(
        db,
        scope=scope,
        invoice_id=invoice,
        total=b._money(total),
        occurred_at=NOW,
        source_ref=ref,
        reason="made up",
        actor_ref="made-up",
        numbering=b.NUMBERING,
    )


def _give_back(db, scope, payer, part):
    return passing.give_back(
        db,
        scope,
        passing.GivePartBack(
            billing_account_id=payer, part_id=part.id, occurred_at=NOW
        ),
    )


def _bounce(db, scope, paid, amount: str) -> None:
    money_back.give_money_back(
        db,
        scope=scope,
        settlement_id=paid,
        amount=b._money(amount),
        occurred_at=NOW,
        source_ref=str(uuid4()),
        reason="made up",
        actor_ref="test",
        numbering=b.NUMBERING,
        never_came_in=True,
        may_free_set_aside=True,
    )


def _waiting_money(db, scope):
    check = next(c for c in money_checks.CHECKS if c.code == "billing.part_money_waits")
    return check.find(db, scope.tenant_id)


@pytest.mark.parametrize("contract_type", ["postpaid", "prepaid"])
def test_what_a_credit_frees_on_a_part_goes_back_once(scratch, contract_type):
    """120.00 passed on, 48.00 credited: 48.00 is the payer's again, once, and
    72.00 stays paid. Nothing is left owing."""
    scope, theirs, invoice, [(payer, paid)] = _world(
        scratch, contract_type=contract_type
    )
    with session(scratch, scope) as db:
        _pass_on(db, scope, payer, theirs, invoice, str(uuid4()))
        freed = b._money("48.00").amount
        assert money_back.back_to_payers(db, scope, invoice, freed) == freed
        _credit(db, scope, invoice, "48.00", "credit-48")
        part = _part(db, scope, paid)
        assert [row.amount for row in _waiting_money(db, scope)] == [48]
        _give_back(db, scope, payer, part)
        assert _used(db, scope, paid) == 72
        assert passing.stands_for(db, scope, part) == 72
        assert passing.unused_on_parts(db, scope, theirs) == 0
        assert holds.free_money(db, scope=scope, account_id=payer) == 128
        assert holds.free_money(db, scope=scope, account_id=theirs) == 0
        assert _open(db, scope, invoice) == 0
        assert not _differences(db, scope)
        assert not _waiting_money(db, scope)
        with pytest.raises(BillingRuleViolation) as refused:
            _give_back(db, scope, payer, part)
        assert refused.value.code == "part_nothing_free"


@pytest.mark.parametrize("given_back_first", [True, False])
def test_a_bounce_counts_what_still_stands(scratch, given_back_first):
    """72.00 of 120.00 is credited, given back or still waiting on the part: the
    bounce takes 48.00 from the invoice and the payer never gets 72.00 twice."""
    scope, theirs, invoice, [(payer, paid)] = _world(scratch)
    with session(scratch, scope) as db:
        _pass_on(db, scope, payer, theirs, invoice, str(uuid4()))
        _credit(db, scope, invoice, "72.00", "credit-72")
        part = _part(db, scope, paid)
        if given_back_first:
            _give_back(db, scope, payer, part)
        _bounce(db, scope, paid, "200.00")
        assert _open(db, scope, invoice) == 48
        assert passing.stands_for(db, scope, part) == 0
        assert passing.unused_on_parts(db, scope, theirs) == 0
        assert holds.free_money(db, scope=scope, account_id=payer) == 0
        assert not _differences(db, scope)


def test_a_part_something_was_freed_of_is_not_taken_back_whole(scratch) -> None:
    scope, theirs, invoice, [(payer, _paid)] = _world(scratch)
    line = str(uuid4())
    with session(scratch, scope) as db:
        _pass_on(db, scope, payer, theirs, invoice, line)
        _credit(db, scope, invoice, "48.00", "credit-48")
        with pytest.raises(BillingRuleViolation) as refused:
            passing.take_part_back(
                db,
                scope,
                passing.TakePartBack(
                    billing_account_id=payer,
                    line_ref=line,
                    occurred_at=NOW,
                    source_ref="back-1",
                    reason="made up",
                ),
            )
        assert refused.value.code == "part_changed"


def test_bill_again_is_refused_and_the_credit_note_frees_the_money(scratch) -> None:
    scope, theirs, invoice, [(payer, paid)] = _world(scratch, contract_type="prepaid")
    with session(scratch, scope) as db:
        _pass_on(db, scope, payer, theirs, invoice, str(uuid4()))
        with pytest.raises(BillingRuleViolation) as refused:
            money_back.void_invoice(
                db,
                scope=scope,
                document_id=invoice,
                actor_ref="made-up",
                occurred_at=NOW,
                source_ref="void-1",
                billed_again=True,
            )
        assert refused.value.code == "void_paid_by_another"
        _credit(db, scope, invoice, "120.00", "credit-all")
        _give_back(db, scope, payer, _part(db, scope, paid))
        assert _used(db, scope, paid) == 0
        assert holds.free_money(db, scope=scope, account_id=payer) == 200
        assert not _differences(db, scope)
