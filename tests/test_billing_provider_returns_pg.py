"""Money a provider gave back, in billing's books, on PostgreSQL (job P: MF02,
MF03). Made-up figures: a 120.00 invoice (VAT 20.00 in it). Written, never run.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier
from uuid import uuid4

import pytest
import sqlalchemy as sa
from dotmac_billing import (
    earmarks,
    models,
    money_back,
    passing,
    provider_losses,
    queries,
    service,
    tax_back,
)
from dotmac_billing.commands import AllocationCommand, ReversePostingGroupCommand
from dotmac_billing.errors import BillingRuleViolation
from dotmac_billing.manifest import module as billing_module
from dotmac_billing.money_commands import BillingPorts, billing_commands
from dotmac_billing.provider_losses import BookProviderLoss, TakeBackProviderLoss
from dotmac_kernel import booking, command_guard
from dotmac_kernel import commands as road
from dotmac_kernel.audit_record import set_audit_actor
from dotmac_kernel.commands import Key, run_command
from dotmac_kernel.idempotency import IdempotencyConflict
from dotmac_kernel.lists import STAFF, ListContext
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import upsert_by_key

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
from tests.test_billing_command_repeats_pg import _hold
from tests.test_billing_payment_for_others_pg import _pass_on, _world

#: The day every return is recorded and reversed: the default terms are in force
#: by then (they begin half a day before it).
NOW = BASE


@pytest.fixture(scope="module")
def scratch():
    with scratch_database() as urls:
        yield urls


def _paid_invoice(scratch, contract_type: str = "prepaid"):
    """One 120.00 invoice paid in full: (scope, account, invoice, payment)."""
    scope = new_scope(scratch)
    with session(scratch, scope) as db:
        seed_default_terms(db, scope, contract_type=contract_type)
        account = seed_account(db, scope).id
        db.commit()
    paid = deposit(scratch, scope, account, "120.00").settlement_id
    with session(scratch, scope) as db:
        owner = db.get(models.BillingAccount, account)
        invoice = seed_invoice(db, scope, owner, issued_at=BASE).id
        service.allocate_settlement(
            db,
            scope=scope,
            command=AllocationCommand(
                paid, invoice, b._money("120.00"), BASE, str(uuid4())
            ),
        )
        db.commit()
        prepaid = service._is_prepaid(db, scope=scope, account_id=account, at=NOW)
        assert prepaid is (contract_type == "prepaid")
    return scope, account, invoice, paid


def _back(db, scope, settlement_id, amount, *, how="gave_back", beside=(), ref=None):
    return money_back.give_money_back(
        db,
        scope=scope,
        settlement_id=settlement_id,
        amount=b._money(amount),
        occurred_at=NOW,
        source_ref=ref or str(uuid4()),
        reason="made up",
        actor_ref="person",
        numbering=b.NUMBERING,
        never_came_in=how == "bank_took",
        already_gone=how,
        beside=beside,
    )


def _open(db, scope, invoice):
    document = db.get(models.BillingDocument, invoice)
    return service._document_outstanding(db, scope=scope, document=document)


def _ids(db, scope, settlement_id):
    return tuple(
        one.posting_group_id for one in money_back.gone_back(db, scope, settlement_id)
    )


def test_a_part_refund_of_a_prepaid_payment_leaves_no_debt(scratch) -> None:
    scope, _, invoice, paid = _paid_invoice(scratch)
    with session(scratch, scope) as db:
        first = _back(db, scope, paid, "48.00", ref="provider-return:1:0")
        assert _open(db, scope, invoice) == 0
        (note,) = db.scalars(
            sa.select(models.BillingDocument).where(
                models.BillingDocument.credits_document_id == invoice
            )
        ).all()
        assert (note.grand_total, note.tax_total) == (48, 8)
        # the same press again: the same answer, nothing booked twice
        assert _back(db, scope, paid, "48.00", ref="provider-return:1:0") == first
        assert _ids(db, scope, paid) == (first,)
        # the money did come in: nothing says it bounced
        assert not money_back.bounced_since(
            db,
            scope.tenant_id,
            db.get(models.BillingDocument, invoice).billing_account_id,
            BASE.replace(year=2000),
        )


def test_several_refunds_and_each_is_answered_against_what_stands(scratch) -> None:
    scope, _, invoice, paid = _paid_invoice(scratch)
    with session(scratch, scope) as db:
        first = _back(db, scope, paid, "48.00")
        with pytest.raises(BillingRuleViolation) as refused:
            _back(db, scope, paid, "48.00")
        assert refused.value.code == "billing.taken_back_already"
        assert "NGN 48.00" in str(refused.value)
        second = _back(db, scope, paid, "48.00", beside=(first,))
        # one time for both: no order between them is promised
        assert set(_ids(db, scope, paid)) == {first, second}
        assert _open(db, scope, invoice) == 0
        with pytest.raises(BillingRuleViolation):
            _back(db, scope, paid, "48.00", beside=(first, second))


def test_a_dispute_lost_and_brought_back_by_one_reversal(scratch) -> None:
    scope, account, invoice, paid = _paid_invoice(scratch)
    since = BASE.replace(year=2000)
    with session(scratch, scope) as db:
        took = _back(db, scope, paid, "120.00", how="bank_took")
        assert money_back.bounced_since(db, scope.tenant_id, account, since)
        assert not queries.has_paid(
            db, scope=scope, billing_account_ids=(account,), since=since
        )
        money_back.reverse_refund(
            db,
            scope,
            ReversePostingGroupCommand(took, NOW, str(uuid4())),
            actor_ref="person",
        )
        assert not money_back.bounced_since(db, scope.tenant_id, account, since)
        assert not money_back.bounces_since(db, scope.tenant_id, account, since)
        assert queries.has_paid(
            db, scope=scope, billing_account_ids=(account,), since=since
        )
        # the credit note stays: the money is the customer's unused money
        assert _open(db, scope, invoice) == 0
        assert service._settlement_used(db, scope=scope, settlement_id=paid) == 0
        assert _ids(db, scope, paid) == ()


def test_gave_back_is_refused_while_tax_is_off(scratch, monkeypatch) -> None:
    scope, _, _, paid = _paid_invoice(scratch)
    monkeypatch.setattr(tax_back, "register_missing", lambda *a, **k: True)
    with session(scratch, scope) as db:
        with pytest.raises(BillingRuleViolation) as refused:
            _back(db, scope, paid, "48.00")
        assert refused.value.code == "billing.tax_off"


def test_money_set_aside_is_set_aside_again_and_its_owner_told(
    scratch, monkeypatch
) -> None:
    scope = new_scope(scratch)
    with session(scratch, scope) as db:
        seed_default_terms(db, scope)
        account = seed_account(db, scope).id
        db.commit()
    paid = deposit(scratch, scope, account, "40.00").settlement_id
    with session(scratch, scope) as db:
        earmarks.earmark_settlement(
            db, scope=scope, command=_hold(scope, account, paid, "30.00")
        )
        claim = earmarks.claim_on(db, scope, paid)
        refund = money_back.give_money_back(
            db,
            scope=scope,
            settlement_id=paid,
            amount=b._money("40.00"),
            occurred_at=NOW,
            source_ref=str(uuid4()),
            reason="made up",
            actor_ref="person",
            numbering=b.NUMBERING,
            may_free_set_aside=True,
        )
        undo = ReversePostingGroupCommand(refund, NOW, str(uuid4()))
        monkeypatch.setattr(earmarks, "ON_PUT_BACK", [])
        # nobody to tell: refused, and the save is taken back whole
        with pytest.raises(BillingRuleViolation), db.begin_nested():
            money_back.reverse_refund(db, scope, undo, actor_ref="person")
        told: list[tuple[object, ...]] = []
        monkeypatch.setattr(
            earmarks, "ON_PUT_BACK", [lambda *args: told.append(args[1:])]
        )
        money_back.reverse_refund(db, scope, undo, actor_ref="person")
        assert earmarks.held_of_claim(db, scope, claim) == 30
        ((tenant, settlement, reversed_id, _),) = told
        assert (tenant, settlement, reversed_id) == (scope.tenant_id, paid, refund)
        money_back.reverse_refund(db, scope, undo, actor_ref="person")
        assert len(told) == 1  # the same reversal again tells nobody


def test_only_what_is_missing_comes_back_from_a_part(scratch) -> None:
    """The payer's own money first; a second return books its own entries."""
    scope, theirs, invoice, [(payer, paid)] = _world(scratch)
    with session(scratch, scope) as db:
        _pass_on(db, scope, payer, theirs, invoice, "line-1")
        # 200 paid, 120 passed on: the first 100 takes 80 own and 20 of the part
        first = _back(db, scope, paid, "100.00", how="bank_took", ref="return-1")
        (part,) = passing.standing_parts(db, scope, paid)
        assert passing.stands_for(db, scope, part) == 100
        assert _open(db, scope, invoice) == 20
        _back(
            db,
            scope,
            paid,
            "100.00",
            how="bank_took",
            ref="return-2",
            beside=(first,),
        )
        assert not passing.standing_parts(db, scope, paid)
        assert _open(db, scope, invoice) == 120
        # only the payer's own entry is reversed, never a part's
        of_part = db.scalar(
            sa.select(models.PostingGroup.id).where(
                models.PostingGroup.tenant_id == scope.tenant_id,
                models.PostingGroup.source_ref == f"return-1:part:{part.id}",
            )
        )
        with pytest.raises(BillingRuleViolation) as refused:
            money_back.reverse_refund(
                db,
                scope,
                ReversePostingGroupCommand(of_part, NOW, str(uuid4())),
                actor_ref="person",
            )
        assert refused.value.code == "billing.refund_of_a_part"


def test_a_return_of_one_payment_leaves_the_other_alone(scratch) -> None:
    scope, account, _, paid = _paid_invoice(scratch)
    other = deposit(scratch, scope, account, "50.00").settlement_id
    with session(scratch, scope) as db:
        _back(db, scope, paid, "120.00")
        assert money_back.gone_back(db, scope, other) == ()
        assert service._settlement_used(db, scope=scope, settlement_id=other) == 0


def test_two_people_at_once_take_it_back_once(scratch) -> None:
    scope, _, _, paid = _paid_invoice(scratch)
    together = Barrier(2)

    def one(number: int) -> str:
        with session(scratch, scope) as db:
            together.wait(timeout=30)
            try:
                _back(db, scope, paid, "48.00", ref=f"return:{number}")
            except BillingRuleViolation as refused:
                db.rollback()
                return refused.code
            db.commit()
            return "recorded"

    # the outer session keeps the rights installed while the two threads run
    with session(scratch, scope), ThreadPoolExecutor(2) as pool:
        said = sorted(pool.map(one, range(2)))
    assert said == ["billing.taken_back_already", "recorded"]
    with session(scratch, scope) as db:
        assert len(money_back.gone_back(db, scope, paid)) == 1


def _take_back_pressed(scratch, scope, value) -> None:
    """ "Take this loss back", as a signed-in person's press, the guard on."""
    command_guard.guard([billing_module])
    with b._session(scratch[1], scope) as db:
        actor = str(uuid4())
        set_audit_actor(db, actor_type="user", actor_id=actor)
        ctx = ListContext(
            db=db,
            tenant_id=scope.tenant_id,
            actor=None,
            actor_id=actor,
            now=NOW,
            audience=STAFF,
        )
        command = billing_commands(BillingPorts())["billing.provider_loss.take_back"]
        run_command(ctx, command, value, Key("form", str(uuid4())))
        db.commit()


def test_our_loss_is_booked_once_and_sent_with_the_day(scratch, monkeypatch) -> None:
    monkeypatch.setattr(road, "_permitted", lambda *args: True)
    monkeypatch.setattr(booking, "_ledger", None)
    booking.bind_ledger(booking.OrderKeeper())
    scope = new_scope(scratch)
    said = BookProviderLoss(uuid4(), "paystack", "REF-1", "NGN", Decimal("40"), "p")
    with session(scratch, scope) as db:
        upsert_by_key(
            db, SettingDomain.display, "currency", "NGN", tenant_id=scope.tenant_id
        )
        made = provider_losses.book(db, scope, said, NOW)
        assert provider_losses.book(db, scope, said, NOW).id == made.id
        with pytest.raises(IdempotencyConflict):
            provider_losses.book(
                db,
                scope,
                BookProviderLoss(
                    said.return_id, "paystack", "REF-1", "NGN", Decimal("41"), "p"
                ),
                NOW,
            )
        # no books here: it waits in the daily total, as cost and provider
        (order,) = provider_losses.kept(db, scope.tenant_id, sa.select(sa.null()))
        assert [line[0] for line in order.entry["lines"]] == [
            "role:cash",
            "role:provider_loss",
        ]
        taken_back = TakeBackProviderLoss(made.id, made.day, "wrong")
        db.commit()
    _take_back_pressed(scratch, scope, taken_back)
    with session(scratch, scope) as db:
        assert provider_losses.standing(db, scope.tenant_id, said.return_id) is None
        # the same press again must not book a loss that no longer stands
        with pytest.raises(BillingRuleViolation), db.begin_nested():
            provider_losses.book(db, scope, said, NOW)
