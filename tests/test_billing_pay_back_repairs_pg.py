"""Paying credit back: an order's money, a bounce, and what may follow an
order's own command. Made-up figures."""

from __future__ import annotations

from datetime import UTC
from decimal import Decimal
from uuid import uuid4

import pytest
from dotmac_billing import earmarks, models, money_commands, pay_back
from dotmac_billing.errors import BillingRuleViolation
from dotmac_billing.money_back import give_money_back, given_back_of
from dotmac_billing.money_buttons import _bounce_asked
from dotmac_kernel.commands import Because, Locked
from dotmac_kernel.lists import ListContext

from tests import test_billing_isolation as b
from tests.money_flows_fixtures import BASE, session
from tests.test_billing_command_repeats_pg import _hold
from tests.test_billing_pay_back_pg import _ask, _free, _paid, _world, scratch

__all__ = ["scratch"]  # the module's fixture

ORDER = ("sales", "order", "o-1")


def _set_aside(db, scope, account, settlement_id):
    earmarks.earmark_settlement(
        db, scope=scope, command=_hold(scope, account, settlement_id, "30.00")
    )


def _ask_order(db, scope, account, settlement_id, order=ORDER, ref="request-2"):
    return pay_back.AskPayBack(
        billing_account_id=account,
        settlement_id=settlement_id,
        amount=b._money("30.00"),
        request_ref=ref,
        occurred_at=BASE,
        source_ref=str(uuid4()),
        reason="order cancelled",
        actor_ref="person",
        of_order=order,
    )


def _bounce(db, scope, settlement_id, amount="40.00", **said):
    give_money_back(
        db,
        scope=scope,
        settlement_id=settlement_id,
        amount=b._money(amount),
        occurred_at=BASE,
        source_ref=str(uuid4()),
        reason="the bank took it back",
        actor_ref="person",
        numbering=b.NUMBERING,
        never_came_in=True,
        **said,
    )


def _because(module="sales"):
    return Because(module, f"{module}.order_payment.give_back", uuid4())


def _locked(db, scope):
    return Locked({}, "person", scope.tenant_id, db)


def test_an_orders_request_can_be_cancelled_and_is_the_orders_again(scratch) -> None:
    scope, account, settlement_id = _world(scratch)
    with session(scratch, scope) as db:
        _set_aside(db, scope, account, settlement_id)
        asked = pay_back.ask(
            db,
            scope,
            _ask_order(db, scope, account, settlement_id),
            numbering=b.NUMBERING,
        ).id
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
        assert pay_back.reversed_already(db, scope, asked)
        claim = earmarks.claim_on(db, scope, settlement_id)
        assert earmarks.held_of_claim(db, scope, claim) == Decimal("30")


def test_the_bounce_button_counts_what_is_asked_back(scratch) -> None:
    scope, account, settlement_id = _world(scratch)
    with session(scratch, scope) as db:
        _ask(db, scope, account, settlement_id, "30.00")
        ctx = ListContext(
            db=db,
            tenant_id=scope.tenant_id,
            actor=None,
            actor_id="person",
            now=BASE.astimezone(UTC),
            audience="staff",
        )
        _, money, unused, losses = _bounce_asked(ctx, settlement_id, {})
    assert money.amount == Decimal("40") and unused == Decimal("40")
    assert losses == []


def test_a_bounce_under_money_already_sent_is_recorded_and_owed(
    scratch, monkeypatch
) -> None:
    scope, account, settlement_id = _world(scratch)
    monkeypatch.setattr(pay_back, "ON_WITHDRAWN", [lambda *_: True])
    with session(scratch, scope) as db:
        asked = _ask(db, scope, account, settlement_id)
        _paid(db, scope, account, asked)
        # 30 of the 40 were sent: a prepaid customer's excess is our loss, ticked
        with pytest.raises(BillingRuleViolation) as caught, db.begin_nested():
            _bounce(db, scope, settlement_id)
        assert caught.value.code == "billing.loss_not_said"
        _bounce(db, scope, settlement_id, our_loss=True, may_book_loss=True)
        # what was sent is never undone
        assert not pay_back.reversed_already(db, scope, asked)
        assert pay_back.standing_paid(db, scope, asked) is not None
        assert given_back_of(db, scope, settlement_id).our_loss == 30


def test_paid_is_still_accepted_only_for_what_a_bounce_undid(
    scratch, monkeypatch
) -> None:
    scope, account, settlement_id = _world(scratch)
    # nothing sent and nothing with the bank: the request stops
    monkeypatch.setattr(pay_back, "ON_WITHDRAWN", [lambda *_: False])
    with session(scratch, scope) as db:
        asked = _ask(db, scope, account, settlement_id)
        _bounce(db, scope, settlement_id)
        with pytest.raises(BillingRuleViolation) as caught:
            _paid(db, scope, account, asked)
        assert caught.value.code == "billing.pay_back_cancelled"
        pay_back.paid(
            db,
            scope,
            pay_back.PayBackSent(
                billing_account_id=account,
                asked_group_id=asked,
                cash_ref="1010",
                occurred_at=BASE,
                source_ref=str(uuid4()),
                after_bounce=True,
            ),
        )
        assert pay_back.standing_paid(db, scope, asked) is not None
        assert _free(db, scope, account) == 0


def test_an_orders_refund_follows_only_for_that_orders_money(scratch) -> None:
    scope, account, settlement_id = _world(scratch)
    with session(scratch, scope) as db:
        follows = money_commands._pay_back_follows
        value = _ask_order(db, scope, account, settlement_id)
        assert not follows(_locked(db, scope), value, _because())  # nothing set aside
        _set_aside(db, scope, account, settlement_id)
        assert follows(_locked(db, scope), value, _because())
        assert not follows(_locked(db, scope), value, _because("procurement"))
        other = _ask_order(
            db, scope, account, settlement_id, order=("sales", "order", "o-2")
        )
        assert not follows(_locked(db, scope), other, _because())
        plain = _ask_order(db, scope, account, settlement_id, order=None)
        assert not follows(_locked(db, scope), plain, _because())


def test_only_the_commands_with_an_answer_may_follow() -> None:
    commands = money_commands.billing_commands(money_commands.BillingPorts())
    assert {name for name, one in commands.items() if one.consequence} == {
        "billing.invoice.credit",
        "billing.pay_back.ask",
    }
    assert commands["billing.invoice.credit"].record is models.BillingDocument
