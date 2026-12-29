"""A provider's money naming an order is its deposit. Made-up figures."""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_billing import earmarks
from dotmac_billing.money_back import give_money_back
from dotmac_money_flows import OrderOwed, bind_order_facts, order_port
from dotmac_money_flows.contracts import SettlementTargetV1, SettleState
from dotmac_money_flows.order_port import tell_order
from dotmac_payments import PaymentPurpose

from tests import test_billing_isolation as b
from tests.money_flows_fixtures import (
    BASE,
    RecordingTargets,
    assembly_settle,
    make_ports,
    new_scope,
    scratch_database,
    seed_account,
    seed_default_terms,
    seed_invoice,
    seed_payment,
    session,
    unrestricted,
)


@pytest.fixture(scope="module")
def scratch():
    with scratch_database() as urls:
        yield urls


#: What waits to be told to the owner of the order, after the booking's save.
QUEUED: list = []


def _tell(scratch, scope):
    while QUEUED:
        args = QUEUED.pop(0)
        with session(scratch, scope) as db:
            tell_order(db, args, SimpleNamespace(tenant_id=scope.tenant_id))
            db.commit()


class _Orders:
    def __init__(self, account_id, owing="30.00", waiting=True):
        self.account_id, self.owing, self.waiting = account_id, owing, waiting
        self.told = []
        self.kept = set()

    def owed(self, db, tenant_id, order_id):
        return OrderOwed(
            "SO-1", self.account_id, b._money(self.owing), waiting=self.waiting
        )

    def paid(self, db, tenant_id, order_id, settlement_id, set_aside):
        # one payment is kept once, as the owner of orders does
        if settlement_id not in self.kept:
            self.kept.add(settlement_id)
            self.told.append((order_id, set_aside.amount))

    def taken_back(
        self, db, tenant_id, order_id, settlement_id, amount, booking_id=None
    ):
        self.told.append((order_id, "taken back", amount.amount))


@pytest.fixture(autouse=True)
def unbound(monkeypatch):
    QUEUED.clear()
    monkeypatch.setattr(
        order_port, "enqueue_task", lambda db, **task: QUEUED.append(task["args"])
    )
    yield
    bind_order_facts(None)


def _arrives(scratch, amount, **orders):
    """An account with an unpaid invoice, then money for an order."""
    scope = new_scope(scratch)
    with session(scratch, scope) as db:
        seed_default_terms(db, scope)
        account = seed_account(db, scope)
        seed_invoice(db, scope, account)
        facts = _Orders(account.id, **orders)
        order_id = uuid4()
        payment = seed_payment(
            db,
            scope,
            purpose=PaymentPurpose.ACCOUNT_CREDIT_DEPOSIT,
            amount=amount,
            target_reference=f"order:{order_id}",
        )
        db.commit()
    bind_order_facts(facts)
    targets = RecordingTargets({f"order:{order_id}": SettlementTargetV1(account.id)})
    outcome = assembly_settle(scratch, scope, payment.command(), make_ports(targets))
    return scope, account.id, order_id, facts, outcome


def _held(scratch, scope, settlement_id) -> Decimal:
    with session(scratch, scope) as db:
        claim = earmarks.claim_on(db, scope, settlement_id)
        return Decimal(0) if claim is None else earmarks.held_of_claim(db, scope, claim)


@pytest.mark.parametrize(
    ("amount", "aside"), [("30.00", "30"), ("12.00", "12"), ("45.00", "30")]
)
def test_the_order_takes_what_it_needs_and_no_invoice_takes_the_rest(
    scratch, amount, aside
) -> None:
    scope, account_id, order_id, facts, outcome = _arrives(scratch, amount)
    assert outcome.state is SettleState.SETTLED
    assert facts.told == []  # not in the booking's own save
    _tell(scratch, scope)
    assert facts.told == [(order_id, Decimal(aside))]
    assert _held(scratch, scope, outcome.settlement_id) == Decimal(aside)
    assert unrestricted(scratch, scope, account_id) == Decimal(amount) - Decimal(aside)


def test_a_payment_that_bounces_tells_the_owner_of_the_order(scratch) -> None:
    scope, _, order_id, facts, outcome = _arrives(scratch, "30.00")
    with session(scratch, scope) as db:
        give_money_back(
            db,
            scope=scope,
            settlement_id=outcome.settlement_id,
            amount=b._money("30.00"),
            occurred_at=BASE,
            source_ref=str(uuid4()),
            reason="the bank took it back",
            actor_ref="person",
            numbering=b.NUMBERING,
            never_came_in=True,
        )
        db.commit()
    _tell(scratch, scope)
    # it bounced before the payment was told: only the taking back is said
    assert facts.told == [(order_id, "taken back", Decimal("30"))]


def test_a_part_given_back_before_the_telling_leaves_what_stays(scratch) -> None:
    scope, _, order_id, facts, outcome = _arrives(scratch, "30.00")
    with session(scratch, scope) as db:
        give_money_back(
            db,
            scope=scope,
            settlement_id=outcome.settlement_id,
            amount=b._money("10.00"),
            occurred_at=BASE,
            source_ref=str(uuid4()),
            reason="made up",
            actor_ref="person",
            numbering=b.NUMBERING,
            may_free_set_aside=True,
        )
        db.commit()
    QUEUED.reverse()  # the taking back is told first
    _tell(scratch, scope)
    assert facts.told == [
        (order_id, Decimal("30")),
        (order_id, "taken back", Decimal("10")),
    ]


def test_money_for_an_order_that_no_longer_waits_stays_unused(scratch) -> None:
    scope, account_id, _, facts, outcome = _arrives(scratch, "30.00", waiting=False)
    assert outcome.state is SettleState.UNAPPLIED
    assert facts.told == []
    assert unrestricted(scratch, scope, account_id) == Decimal("30")
