"""Money rules of billing's new roads: set-aside money on a bigger invoice, and
withheld tax claimed on an invoice. Made-up figures. Not run yet."""

from __future__ import annotations

from uuid import uuid4

import pytest
from dotmac_billing import (
    BillingRuleViolation,
    get_withholding_component_position,
    models,
    money_back,
    service,
    write_off,
)
from dotmac_billing.commands import AllocationCommand

from tests import test_billing_isolation as billing
from tests import test_billing_withholding_frozen as frozen
from tests.money_flows_fixtures import (
    new_scope,
    scratch_database,
    seed_default_terms,
    session,
)
from tests.test_billing_command_repeats_pg import _held, _invoice

NOW = billing.NOW
money = billing._money


@pytest.fixture(scope="module")
def scratch():
    with scratch_database() as urls:
        yield urls


def _scope(scratch):
    scope = new_scope(scratch)
    with session(scratch, scope) as db:
        seed_default_terms(db, scope, contract_type="postpaid")
        db.commit()
    return scope


def test_set_aside_money_pays_part_of_a_bigger_invoice(scratch) -> None:
    scope = _scope(scratch)
    with session(scratch, scope) as db:
        held = _held(db, scope)  # 30.00 set aside for the order
        row = models.SettlementEarmark
        claim = db.get(row, held.earmark_id)
        account = db.get(models.BillingAccount, claim.billing_account_id)
        invoice = _invoice(db, scope, account)  # 120.00
        service.allocate_settlement(
            db,
            scope=scope,
            command=AllocationCommand(
                claim.settlement_id, invoice.id, money("30.00"), NOW, str(uuid4())
            ),
        )
        db.commit()


def test_a_claim_leaves_nothing_of_the_withheld_part_waiting(scratch) -> None:
    scope = _scope(scratch)
    with session(scratch, scope) as db:
        _, invoice_id, _ = frozen._invoice(db, scope, elected=True)
        service.claim_expected_withholding(
            db, scope=scope, document_id=invoice_id, actor_ref="test", occurred_at=NOW
        )
        (position,) = get_withholding_component_position(
            db, scope=scope, document_id=invoice_id
        )
        assert position.residual.amount == 0


def test_a_part_credit_with_a_waiting_claim_is_refused(scratch) -> None:
    scope = _scope(scratch)
    with session(scratch, scope) as db:
        _, invoice_id, _ = frozen._invoice(db, scope, elected=True)
        service.claim_expected_withholding(
            db, scope=scope, document_id=invoice_id, actor_ref="test", occurred_at=NOW
        )
        with pytest.raises(BillingRuleViolation) as refused:
            money_back.credit_invoice(
                db,
                scope=scope,
                invoice_id=invoice_id,
                total=money("10.00"),
                occurred_at=NOW,
                source_ref=str(uuid4()),
                reason="made up",
                actor_ref="test",
                numbering=billing.NUMBERING,
            )
        assert refused.value.code.endswith("credit_with_withholding")


def test_set_aside_money_can_be_given_back_but_never_more_than_is_left(
    scratch,
) -> None:
    scope = _scope(scratch)
    with session(scratch, scope) as db:
        held = _held(db, scope)  # 30.00 set aside for the order
        claim = db.get(models.SettlementEarmark, held.earmark_id)
        settlement = db.get(models.ConfirmedSettlement, claim.settlement_id)

        def give_back(amount, *, may=True):
            return money_back.give_money_back(
                db,
                scope=scope,
                settlement_id=settlement.id,
                amount=amount,
                occurred_at=NOW,
                source_ref=str(uuid4()),
                reason="made up",
                actor_ref="test",
                numbering=billing.NUMBERING,
                may_free_set_aside=may,
            )

        with pytest.raises(BillingRuleViolation):
            give_back(money(str(settlement.amount + 1)))
        with pytest.raises(BillingRuleViolation) as refused:
            give_back(money(str(settlement.amount)), may=False)
        assert refused.value.code.endswith("refund_needs_set_aside")
        give_back(money(str(settlement.amount)))
        with pytest.raises(BillingRuleViolation):
            give_back(money("1.00"))


def test_waiting_money_pays_oldest_first_unless_set_otherwise() -> None:
    assert money_back.PAID_FIRST.default == "oldest"


def test_a_write_off_leaves_nothing_open_and_taking_it_back_no_credit(
    scratch,
) -> None:
    scope = _scope(scratch)
    with session(scratch, scope) as db:
        account = db.get(
            models.SettlementEarmark, _held(db, scope).earmark_id
        ).billing_account_id
        invoice = _invoice(db, scope, db.get(models.BillingAccount, account))
        grant_id = write_off.write_off(
            db,
            scope=scope,
            invoice_id=invoice.id,
            occurred_at=NOW,
            source_ref=str(uuid4()),
            actor_ref="test",
        )
        assert service._document_outstanding(db, scope=scope, document=invoice) == 0
        write_off.take_write_off_back(
            db,
            scope=scope,
            grant_id=grant_id,
            occurred_at=NOW,
            source_ref=str(uuid4()),
            actor_ref="test",
        )
        assert service._document_outstanding(db, scope=scope, document=invoice) == (
            invoice.grand_total
        )
        assert service._non_cash_available(db, scope=scope, grant_id=grant_id) == 0
        with pytest.raises(BillingRuleViolation):
            write_off.refuse_write_off(db, scope.tenant_id, grant_id)


def test_an_orders_own_deposit_goes_back_without_the_release_right(scratch) -> None:
    scope = _scope(scratch)
    with session(scratch, scope) as db:
        held = _held(db, scope)
        claim = db.get(models.SettlementEarmark, held.earmark_id)
        settlement = db.get(models.ConfirmedSettlement, claim.settlement_id)

        def give_back(order):
            return money_back.give_money_back(
                db,
                scope=scope,
                settlement_id=settlement.id,
                amount=money(str(settlement.amount)),
                occurred_at=NOW,
                source_ref=str(uuid4()),
                reason="made up",
                actor_ref="test",
                numbering=billing.NUMBERING,
                of_order=order,
            )

        with pytest.raises(BillingRuleViolation):
            give_back(("sales", "order", "another"))
        give_back(("sales", "order", "o-1"))
