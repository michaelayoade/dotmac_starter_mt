"""Money a bank or a provider takes although it was paid back already, on
PostgreSQL (provider money, head 2). A payment of 10,000.00; made-up figures.
Written, never run.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from threading import Barrier, Event
from time import sleep
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from dotmac_banking import bankfile
from dotmac_billing import (
    earmarks,
    holds,
    models,
    money_back,
    money_buttons,
    passing,
    pay_back,
    payout_bookings,
    provider_losses,
    report_datasets,
    service,
)
from dotmac_billing.commands import AllocationCommand, ReversePostingGroupCommand
from dotmac_billing.earmark_contracts import (
    EarmarkSettlementV1,
    SettlementEarmarkTargetV1,
)
from dotmac_billing.errors import BillingRuleViolation
from dotmac_billing.manifest import module as billing_module
from dotmac_billing.money_buttons import _bounce, _bounce_works
from dotmac_billing.money_commands import (
    BillingPorts,
    GiveMoneyBack,
    billing_commands,
)
from dotmac_billing.provider_losses import BookProviderLoss, TakeBackProviderLoss
from dotmac_kernel import booking, command_guard
from dotmac_kernel import commands as road
from dotmac_kernel.action_preview import PreviewAsked, asking, calculated
from dotmac_kernel.audit_record import set_audit_actor
from dotmac_kernel.commands import Key, run_command
from dotmac_kernel.datasets import DatasetQuery
from dotmac_kernel.exceptions import ForbiddenError
from dotmac_kernel.lists import STAFF, ActionRefused, ListContext
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_money_flows import pay_back as flows_pay_back
from dotmac_money_flows.manifest import module as flows_module
from dotmac_money_flows.pay_back_models import CreditPayBack, CreditPayBackLine

from tests import test_billing_isolation as b
from tests import test_billing_no_root_pg as no_root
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
from tests.test_billing_payment_for_others_pg import _pass_on, _world

#: The day every return is recorded, reversed and shown: the default terms are
#: in force by then (they begin half a day before it).
NOW = BASE


@pytest.fixture(scope="module")
def scratch():
    with scratch_database() as urls:
        yield urls


def _money(scratch, contract_type: str = "prepaid", *, invoice: bool = False):
    """One payment of 10,000.00, on one invoice of as much where asked for."""
    scope = new_scope(scratch)
    with session(scratch, scope) as db:
        seed_default_terms(db, scope, contract_type=contract_type)
        _currency(db, scope)
        account = seed_account(db, scope).id
        made = None
        db.commit()
    paid = deposit(scratch, scope, account, "10000.00").settlement_id
    with session(scratch, scope) as db:
        prepaid = service._is_prepaid(db, scope=scope, account_id=account, at=NOW)
        assert prepaid is (contract_type == "prepaid")
    if invoice:
        with session(scratch, scope) as db:
            owner = db.get(models.BillingAccount, account)
            made = seed_invoice(db, scope, owner, net="8333.33", issued_at=BASE).id
            service.allocate_settlement(
                db,
                scope=scope,
                command=AllocationCommand(
                    paid, made, b._money("10000.00"), BASE, str(uuid4())
                ),
            )
            db.commit()
    return scope, account, made, paid


def _asked(db, scope, account, paid, amount="4000.00", *, sent: bool = True):
    request = str(uuid4())
    asked = pay_back.ask(
        db,
        scope,
        pay_back.AskPayBack(
            billing_account_id=account,
            settlement_id=paid,
            amount=b._money(amount),
            request_ref=request,
            occurred_at=BASE,
            source_ref=str(uuid4()),
            reason="asked",
            actor_ref="person",
        ),
        numbering=b.NUMBERING,
    ).id
    if sent:
        pay_back.paid(
            db,
            scope,
            pay_back.PayBackSent(
                billing_account_id=account,
                asked_group_id=asked,
                cash_ref="1010",
                occurred_at=BASE,
                source_ref=str(uuid4()),
            ),
        )
    return asked, request


def _takes(
    db,
    scope,
    paid,
    amount,
    *,
    how="bank_took",
    loss=False,
    beside=None,
    ref=None,
    movement=None,
):
    return money_back.give_money_back(
        db,
        scope=scope,
        settlement_id=paid,
        amount=b._money(amount),
        occurred_at=NOW,
        source_ref=ref or str(uuid4()),
        reason="made up",
        actor_ref="person",
        numbering=b.NUMBERING,
        never_came_in=how == "bank_took",
        already_gone=how,
        beside=beside,
        our_loss=loss,
        may_book_loss=True,
        movement_id=movement,
    )


def _losses(db, scope) -> list[tuple[object, int, str]]:
    """The list "Loss at a payment provider"."""
    row = models.ProviderLoss
    return [
        (one.return_id, int(one.amount), one.status)
        for one in db.scalars(
            sa.select(row).where(row.tenant_id == scope.tenant_id).order_by(row.id)
        )
    ]


def _currency(db, scope, code: str = "NGN") -> None:
    """A loss is booked in the company's own currency only."""
    upsert_by_key(
        db, SettingDomain.display, "currency", code, tenant_id=scope.tenant_id
    )


def _given(db, scope, paid) -> tuple[Decimal, Decimal, Decimal]:
    said = money_back.given_back_of(db, scope, paid)
    return said.customer, said.our_loss, said.owed


def _free(db, scope, account) -> Decimal:
    return holds.free_money(db, scope=scope, account_id=account)


def _lines(db, scope, role: str) -> list[list[tuple[str, int]]]:
    """The books' lines of every entry that names this role."""
    row = models.PostingConsequence
    found = []
    for payload in db.scalars(
        sa.select(row.payload).where(row.tenant_id == scope.tenant_id)
    ):
        lines = sorted((one["role"], one["amount"]) for one in payload["lines"])
        if any(name == role for name, _ in lines):
            found.append(lines)
    return found


def test_a_prepaid_customers_excess_is_our_loss_by_the_tick_only(scratch) -> None:
    scope, account, _, paid = _money(scratch)
    with session(scratch, scope) as db:
        asked, _ = _asked(db, scope, account, paid)
        with pytest.raises(BillingRuleViolation) as refused, db.begin_nested():
            _takes(db, scope, paid, "7000.00")
        assert refused.value.code == "billing.loss_not_said"
        _takes(db, scope, paid, "7000.00", loss=True)
        assert _given(db, scope, paid) == (6000, 1000, 0)
        assert _free(db, scope, account) == 0
        # what was sent is never undone
        assert not pay_back.reversed_already(db, scope, asked)
        assert pay_back.standing_paid(db, scope, asked) is not None
        assert _lines(db, scope, "provider_loss") == [
            [("cash", -100000), ("provider_loss", 100000)]
        ]


@pytest.mark.parametrize("loss", [False, True])
def test_after_use_the_excess_is_owed_or_our_loss_by_choice(scratch, loss) -> None:
    scope, account, _, paid = _money(scratch, "postpaid")
    with session(scratch, scope) as db:
        _, request = _asked(db, scope, account, paid)
        _takes(db, scope, paid, "7000.00", loss=loss)
        assert _given(db, scope, paid) == ((6000, 1000, 0) if loss else (6000, 0, 1000))
        assert pay_back.owed_of(db, scope, request) == (0 if loss else 1000)
        if not loss:
            assert _lines(db, scope, "to_be_paid_back")[-1] == [
                ("cash", -100000),
                ("to_be_paid_back", 100000),
            ]


def test_all_sent_back_leaves_the_customer_nothing_to_answer_for(
    scratch, monkeypatch
) -> None:
    _books_kept(monkeypatch)
    scope, account, _, paid = _money(scratch)
    with session(scratch, scope) as db:
        _asked(db, scope, account, paid, "10000.00")
        made = _takes(db, scope, paid, "4000.00", loss=True)
        assert _given(db, scope, paid) == (0, 4000, 0)
        assert _free(db, scope, account) == 0
        (listed,) = money_back.gone_back(db, scope, paid)
        assert (listed.posting_group_id, listed.amount.amount) == (made, 4000)
        since = BASE.replace(year=2000)
        assert money_back.bounced_since(db, scope.tenant_id, account, since)
        db.commit()
    with _person(scratch, scope) as db:
        # one reversal of the return's entry takes the loss back
        _reverse(db, scope, made)
        assert _given(db, scope, paid) == (0, 0, 0)
        assert not money_back.bounced_since(db, scope.tenant_id, account, since)


@pytest.mark.parametrize(("taken", "stops"), [("7000.00", True), ("3000.00", False)])
def test_an_unsent_request_stops_only_where_unused_money_is_short(
    scratch, taken, stops
) -> None:
    scope, account, _, paid = _money(scratch)
    with session(scratch, scope) as db:
        asked, _ = _asked(db, scope, account, paid, sent=False)
        _takes(db, scope, paid, taken)
        assert pay_back.reversed_already(db, scope, asked) is stops
        assert _free(db, scope, account) == 3000
        assert _given(db, scope, paid) == (Decimal(taken), 0, 0)


def test_a_sent_pay_back_taken_back_too_is_not_cancelled(scratch, monkeypatch) -> None:
    _books_kept(monkeypatch)
    scope, account, _, paid = _money(scratch)
    with session(scratch, scope) as db:
        asked, _ = _asked(db, scope, account, paid)
        made = _takes(db, scope, paid, "7000.00", loss=True)
        row = pay_back.standing_paid(db, scope, asked)
        pay_back.returned(
            db,
            scope,
            pay_back.PayBackReturned(
                billing_account_id=account,
                paid_group_id=row.posting_group_id,
                occurred_at=BASE,
                source_ref=str(uuid4()),
            ),
        )
        cancel = pay_back.CancelPayBack(
            billing_account_id=account,
            asked_group_id=asked,
            occurred_at=BASE,
            source_ref=str(uuid4()),
        )
        with pytest.raises(BillingRuleViolation) as refused:
            pay_back.cancel(db, scope, cancel)
        assert refused.value.code == "billing.pay_back_taken_back"
        db.commit()
    with _person(scratch, scope) as db:
        _reverse(db, scope, made)
    with session(scratch, scope) as db:
        pay_back.cancel(db, scope, cancel)
        assert _free(db, scope, account) == 10000


def test_a_bounce_does_not_stop_a_returned_pay_back_that_was_taken(scratch) -> None:
    scope, account, _, paid = _money(scratch)
    with session(scratch, scope) as db:
        asked, _ = _asked(db, scope, account, paid)
        _takes(db, scope, paid, "7000.00", loss=True)
        sent = pay_back.standing_paid(db, scope, asked)
        pay_back.returned(
            db,
            scope,
            pay_back.PayBackReturned(
                billing_account_id=account,
                paid_group_id=sent.posting_group_id,
                occurred_at=NOW,
                source_ref=str(uuid4()),
            ),
        )
        (earlier,) = money_back.gone_back(db, scope, paid)
        with pytest.raises(BillingRuleViolation) as refused, db.begin_nested():
            _takes(
                db,
                scope,
                paid,
                "3000.00",
                loss=True,
                beside=(earlier.posting_group_id,),
            )
        assert refused.value.code == "billing.pay_back_returned_taken_back"
        # nothing to spend beside the loss
        assert _given(db, scope, paid) == (6000, 1000, 0)
        assert _free(db, scope, account) == 0
        assert not pay_back.reversed_already(db, scope, asked)


def test_the_day_book_counts_money_once_when_it_is_sent(scratch) -> None:
    scope, account, _, paid = _money(scratch)
    with session(scratch, scope) as db:
        _asked(db, scope, account, paid)
        _takes(db, scope, paid, "7000.00", loss=True)
        # 10,000 in, 4,000 sent, 7,000 taken: asking is no line of its own
        assert sum(said for _, said in _day_book(db, scope)) == -1000


def _day_book(db, scope) -> list[tuple[str, int]]:
    query = DatasetQuery(
        viewer=None,  # type: ignore[arg-type]
        columns=(),
        filters={},
        after=None,
        limit=50,
        moment=BASE + timedelta(days=1),
    )
    rows = report_datasets.DAY_BOOK.reader.page(db, scope, query).rows
    return [(str(row["kind"]), int(Decimal(str(row["received"])))) for row in rows]


def test_a_loss_of_its_own_command_and_its_taking_back_are_in_the_day_book(
    scratch, monkeypatch
) -> None:
    _books_kept(monkeypatch)
    scope, _, _, _ = _money(scratch)
    said = BookProviderLoss(uuid4(), "paystack", "R", "NGN", Decimal("40"), "p")
    with session(scratch, scope) as db:
        made = provider_losses.book(db, scope, said, NOW)
        value = TakeBackProviderLoss(made.id, made.day, "it was no loss")
        assert sorted(_day_book(db, scope)) == [
            ("loss at a provider", -40),
            ("receipt", 10000),
        ]
        db.commit()
    with _person(scratch, scope) as db:
        _ask_command(db, scope, "user", "billing.provider_loss.take_back", value)
        assert sorted(_day_book(db, scope)) == [
            ("loss at a provider", -40),
            ("loss taken back", 40),
            ("receipt", 10000),
        ]


def test_one_movement_has_one_loss_whichever_way_it_is_said(
    scratch, monkeypatch
) -> None:
    _books_kept(monkeypatch)
    scope, account, _, paid = _money(scratch)
    movement = uuid4()
    with session(scratch, scope) as db:
        _asked(db, scope, account, paid)
        made = _takes(db, scope, paid, "7000.00", loss=True, movement=movement)
        assert _losses(db, scope) == [(movement, 1000, "booked")]
        # it is in the books with the return's entry, so it sends nothing
        assert not provider_losses.kept(db, scope.tenant_id, None)
        said = BookProviderLoss(movement, "paystack", "R", "NGN", Decimal("1000"), "p")
        with pytest.raises(BillingRuleViolation) as refused, db.begin_nested():
            provider_losses.book(db, scope, said, NOW)
        assert refused.value.code == "billing.provider_loss_already"
        db.commit()
    with _person(scratch, scope) as db:
        _reverse(db, scope, made)
    with session(scratch, scope) as db:
        assert _losses(db, scope) == [(movement, 1000, "unbooked")]
        # the other way round: said by its own command first
        provider_losses.book(db, scope, said, NOW)
        with pytest.raises(BillingRuleViolation) as refused, db.begin_nested():
            _takes(db, scope, paid, "7000.00", loss=True, movement=movement)
        assert refused.value.code == "billing.provider_loss_already"
        assert _given(db, scope, paid) == (0, 0, 0)


def test_a_loss_in_another_currency_is_booked_neither_way(scratch) -> None:
    scope, account, _, paid = _money(scratch)
    with session(scratch, scope) as db:
        _asked(db, scope, account, paid)
        _currency(db, scope, "USD")
        for ask in (
            lambda: _takes(db, scope, paid, "7000.00", loss=True),
            lambda: provider_losses.book(
                db,
                scope,
                BookProviderLoss(uuid4(), "paystack", "R", "NGN", Decimal("1"), "p"),
                NOW,
            ),
        ):
            with pytest.raises(BillingRuleViolation) as refused, db.begin_nested():
                ask()
            assert refused.value.code == "billing.provider_loss_foreign"
        # the preview says it already, in words that say what to do
        values = {"back": "7000", "why": "made up", "our_loss": "1"}
        with pytest.raises(ActionRefused) as said:
            _bounce_works(_screen(db, scope), str(paid), values)
        assert said.value.word == money_buttons._LOSS_FOREIGN
        assert not _losses(db, scope)


def _books_kept(monkeypatch) -> None:
    """Everybody may, and an application without books keeps the entries."""
    monkeypatch.setattr(road, "_permitted", lambda *args: True)
    monkeypatch.setattr("dotmac_billing.money_commands._person_may", lambda *a: True)
    monkeypatch.setattr(booking, "_ledger", None)
    booking.bind_ledger(booking.OrderKeeper())


@pytest.mark.parametrize("refund_first", [True, False])
def test_a_refund_that_fails_after_a_dispute_leaves_no_loss(
    scratch, monkeypatch, refund_first
) -> None:
    _books_kept(monkeypatch)
    scope, account, invoice, paid = _money(scratch, invoice=True)
    with session(scratch, scope) as db:
        if refund_first:
            refund = _takes(db, scope, paid, "4000.00", how="gave_back")
            _takes(db, scope, paid, "10000.00", loss=True, beside=(refund,))
        else:
            dispute = _takes(db, scope, paid, "10000.00")
            refund = _takes(
                db,
                scope,
                paid,
                "4000.00",
                how="gave_back",
                loss=True,
                beside=(dispute,),
            )
        assert _given(db, scope, paid) == (10000, 4000, 0)
        db.commit()
    value = ReversePostingGroupCommand(refund, NOW, str(uuid4()))
    with _person(scratch, scope) as db:
        key = str(uuid4())
        done = _ask_command(db, scope, "user", "billing.refund.reverse", value, key)
        db.commit()
    with _person(scratch, scope) as db:
        # pressed twice: the same answer, nothing recorded a second time
        again = _ask_command(db, scope, "user", "billing.refund.reverse", value, key)
        assert again.record_id == done.record_id
        assert _given(db, scope, paid) == (10000, 0, 0)
        # nothing to spend: the provider holds the money
        assert _free(db, scope, account) == 0
        document = db.get(models.BillingDocument, invoice)
        assert service._document_outstanding(db, scope=scope, document=document) == 0
        with pytest.raises(BillingRuleViolation) as refused, db.begin_nested():
            _ask_command(
                db,
                scope,
                "user",
                "billing.refund.reverse",
                replace(value, source_ref=str(uuid4())),
            )
        assert refused.value.code == "billing.reversed_already"


def test_taken_back_then_undone_then_refunded_again(scratch) -> None:
    scope, account, _, paid = _money(scratch)
    with session(scratch, scope) as db:
        first = _takes(db, scope, paid, "4000.00", how="gave_back")
        money_back.reverse_refund(
            db,
            scope,
            ReversePostingGroupCommand(first, NOW, str(uuid4())),
            actor_ref="person",
        )
        _takes(db, scope, paid, "4000.00", how="gave_back")
        assert _given(db, scope, paid) == (4000, 0, 0)
        assert _free(db, scope, account) == 6000


def test_a_bounce_and_a_refund_at_once_are_answered_one_after_the_other(
    scratch,
) -> None:
    scope, _, _, paid = _money(scratch)
    together = Barrier(2)

    def one(how: str) -> str:
        with session(scratch, scope) as db:
            together.wait(timeout=30)
            try:
                _takes(db, scope, paid, "10000.00", how=how, beside=())
            except BillingRuleViolation as refused:
                db.rollback()
                return refused.code
            db.commit()
            return "recorded"

    with session(scratch, scope), ThreadPoolExecutor(2) as pool:
        said = sorted(pool.map(one, ("bank_took", "gave_back")))
    assert said == ["billing.taken_back_already", "recorded"]


def test_a_bank_confirming_during_a_bounce_waits_for_it_or_it_for_the_bank(
    scratch, monkeypatch
) -> None:
    """Banking's own lock of the line, taken in the order Banking takes it: in
    the other order the two wait for each other and one of them fails."""
    scope, account, _, paid = _money(scratch)
    with session(scratch, scope) as db:
        asked, request = _asked(db, scope, account, paid, sent=False)
        _request_row(db, scope, account, paid, asked, request)
        db.commit()
    item = UUID(request)

    def banking_locks(db) -> None:
        bankfile._one_at_a_time(db, scope.tenant_id, "money_flows.pay_back", item)

    def with_bank(db, *args) -> bool:
        banking_locks(db)
        return True

    monkeypatch.setattr(flows_pay_back, "_may_be_with_bank", with_bank)
    held = Event()

    def confirm() -> None:
        with session(scratch, scope) as db:
            flows_pay_back.lock_before_the_bank(db, scope.tenant_id, [item])
            banking_locks(db)
            held.set()
            sleep(1)  # the bounce is at its locks now
            db.scalar(
                sa.select(CreditPayBack)
                .where(CreditPayBack.id == item)
                .with_for_update()
            )
            db.commit()

    def bounce() -> None:
        held.wait(timeout=30)
        with session(scratch, scope) as db:
            _takes(db, scope, paid, "7000.00", loss=True)
            db.commit()

    with session(scratch, scope), ThreadPoolExecutor(2) as pool:
        for done in [pool.submit(confirm), pool.submit(bounce)]:
            done.result(timeout=60)
    with session(scratch, scope) as db:
        assert _given(db, scope, paid) == (6000, 1000, 0)


def test_a_part_passed_on_is_taken_and_brought_back_prepaid(scratch) -> None:
    scope, theirs, invoice, [(payer, paid)] = _world(scratch, contract_type="prepaid")
    with session(scratch, scope) as db:
        _pass_on(db, scope, payer, theirs, invoice, "line-1")
        made = _takes(db, scope, paid, "200.00")
        assert not passing.standing_parts(db, scope, paid)
        money_back.reverse_refund(
            db,
            scope,
            ReversePostingGroupCommand(made, NOW, str(uuid4())),
            actor_ref="person",
        )
        # the whole sum is the payer's unused money
        assert service._settlement_used(db, scope=scope, settlement_id=paid) == 0


def test_money_set_aside_for_two_orders_is_not_taken_back(scratch, monkeypatch) -> None:
    scope, account, _, paid = _money(scratch)
    told: list[tuple[object, ...]] = []
    monkeypatch.setattr(money_back, "ON_TAKEN_BACK", [lambda *a: told.append(a[3])])
    with session(scratch, scope) as db:
        earmarks.earmark_settlement(
            db,
            scope=scope,
            command=EarmarkSettlementV1(
                scope=scope,
                billing_account_id=account,
                settlement_id=paid,
                amount=b._money("8000.00"),
                producer_ref="sales",
                targets=tuple(
                    SettlementEarmarkTargetV1(
                        "sales", "order", order, "1", b._money("4000.00")
                    )
                    for order in ("o-1", "o-2")
                ),
                source_ref=str(uuid4()),
                occurred_at=NOW,
            ),
        )
        with pytest.raises(BillingRuleViolation) as refused, db.begin_nested():
            _takes(db, scope, paid, "6000.00", beside=())
        assert refused.value.code == "billing.set_aside_for_two"
        assert _given(db, scope, paid) == (0, 0, 0)
        # the free money still goes back, and no order is told of it
        _takes(db, scope, paid, "2000.00", beside=())
        assert _given(db, scope, paid) == (2000, 0, 0)
    assert not told


def _person(scratch, scope):
    """A session in no job, as a signed-in person's press has, with the kernel's
    guard on, as in an application."""
    command_guard.guard([billing_module, flows_module])
    return b._session(scratch[1], scope)


def _ask_command(db, scope, actor_type: str, name: str, value: object, key: str = ""):
    actor = str(uuid4())
    set_audit_actor(db, actor_type=actor_type, actor_id=actor)
    ctx = ListContext(
        db=db,
        tenant_id=scope.tenant_id,
        actor=None,
        actor_id=actor,
        now=NOW,
        audience=STAFF,
    )
    commands = billing_commands(BillingPorts(numbering=b.NUMBERING))
    return run_command(ctx, commands[name], value, Key("form", key or str(uuid4())))


def _reverse(db, scope, made) -> None:
    """The press "reverse" on a return's entry, saved."""
    value = ReversePostingGroupCommand(made, NOW, str(uuid4()))
    _ask_command(db, scope, "user", "billing.refund.reverse", value)
    db.commit()


def _value(paid, **said) -> GiveMoneyBack:
    return GiveMoneyBack(
        settlement_id=paid,
        amount=b._money("7000.00"),
        occurred_at=NOW,
        source_ref=str(uuid4()),
        reason="made up",
        actor_ref="person",
        **said,
    )


def test_a_job_gives_nothing_back(scratch, monkeypatch) -> None:
    monkeypatch.setattr(road, "_permitted", lambda *args: True)
    scope, _, _, paid = _money(scratch)
    with (
        session(scratch, scope) as db,
        pytest.raises(ForbiddenError, match=r"Only a person does this\."),
    ):
        _ask_command(db, scope, "job", "billing.payment.give_back", _value(paid))


def test_the_bounce_command_books_the_loss_with_it(scratch, monkeypatch) -> None:
    monkeypatch.setattr(road, "_permitted", lambda *args: True)
    monkeypatch.setattr(booking, "_ledger", None)
    booking.bind_ledger(booking.OrderKeeper())
    scope, account, _, paid = _money(scratch)
    with session(scratch, scope) as db:
        _asked(db, scope, account, paid)
        db.commit()
    with _person(scratch, scope) as db:
        value = _value(paid, never_came_in=True, our_loss=True)
        monkeypatch.setattr(
            "dotmac_billing.money_commands._person_may", lambda *a: False
        )
        with pytest.raises(BillingRuleViolation) as refused, db.begin_nested():
            _ask_command(db, scope, "user", "billing.payment.bounce", value)
        assert refused.value.code == "billing.loss_not_yours"
        monkeypatch.setattr(
            "dotmac_billing.money_commands._person_may", lambda *a: True
        )
        _ask_command(db, scope, "user", "billing.payment.bounce", value)
        assert _given(db, scope, paid) == (6000, 1000, 0)
        assert len(_lines(db, scope, "provider_loss")) == 1


def test_a_loss_by_its_own_command_waits_and_is_taken_back(
    scratch, monkeypatch
) -> None:
    monkeypatch.setattr(road, "_permitted", lambda *args: True)
    monkeypatch.setattr(booking, "_ledger", None)
    booking.bind_ledger(booking.OrderKeeper())
    scope, _ = no_root._waiting_payout(scratch)  # a company with its currency set
    lost = BookProviderLoss(uuid4(), "paystack", "REF-1", "NGN", Decimal("40"), "p")
    with _person(scratch, scope) as db:
        made = _ask_command(db, scope, "user", "billing.provider_loss.book", lost)
        (waiting,) = provider_losses.kept(db, scope.tenant_id, None)
        assert waiting.order_id == made.record_id
        _ask_command(
            db,
            scope,
            "user",
            "billing.provider_loss.take_back",
            TakeBackProviderLoss(
                made.record_id,
                db.get_one(models.ProviderLoss, made.record_id).day,
                "it was no loss",
            ),
        )
        assert provider_losses.standing(db, scope.tenant_id, lost.return_id) is None
        assert not provider_losses.kept(db, scope.tenant_id, None)


def test_the_days_total_of_a_payout_with_money_brought_back(scratch) -> None:
    scope, value = no_root._waiting_payout(scratch)
    value = replace(value, brought_back=Decimal("10000"), net=Decimal("107000"))
    with session(scratch, scope) as db:
        payout_bookings.book(db, scope, value)
        (order,) = payout_bookings.kept(db, scope.tenant_id, None)
        # the provider holds less by 100,000 - 1,500 + 10,000
        credits = sorted((line[0], line[2]) for line in order.entry["lines"])
        assert ("role:cash", "108500") in credits


def _screen(db, scope) -> ListContext:
    actor = str(uuid4())
    set_audit_actor(db, actor_type="user", actor_id=actor)
    return ListContext(
        db=db,
        tenant_id=scope.tenant_id,
        actor=None,
        actor_id=actor,
        now=NOW,
        audience=STAFF,
        key=str(uuid4()),
    )


def test_the_preview_is_about_exactly_the_entries_it_lists(scratch) -> None:
    scope, _, _, paid = _money(scratch)
    with session(scratch, scope) as db:
        first = _takes(db, scope, paid, "4000.00", how="gave_back")
        shown = _bounce_works(_screen(db, scope), str(paid), {})
        money_back.reverse_refund(
            db,
            scope,
            ReversePostingGroupCommand(first, NOW, str(uuid4())),
            actor_ref="person",
        )
        _takes(db, scope, paid, "4000.00", how="gave_back")
        again = _bounce_works(_screen(db, scope), str(paid), {})
        # the same words, about another entry
        assert shown.rows == again.rows and shown.bound != again.bound


def test_an_unticked_box_does_not_say_it_is_another_one(scratch, monkeypatch) -> None:
    monkeypatch.setattr(road, "_permitted", lambda *args: True)
    scope, _, _, paid = _money(scratch)
    with session(scratch, scope) as db:
        _takes(db, scope, paid, "4000.00", how="gave_back")
        db.commit()
    with _person(scratch, scope) as db:
        with pytest.raises(ActionRefused) as refused, db.begin_nested():
            _bounce(
                _screen(db, scope),
                paid,
                {"back": "4000", "why": "made up", "another": "0"},
            )
        assert refused.value.word == money_buttons._TAKEN_BACK
        assert _given(db, scope, paid) == (4000, 0, 0)


def test_the_reversal_asks_the_right_the_loss_is_taken_back_with(
    scratch, monkeypatch
) -> None:
    monkeypatch.setattr(road, "_permitted", lambda *args: True)
    monkeypatch.setattr(booking, "_ledger", None)
    booking.bind_ledger(booking.OrderKeeper())
    restored: list[object] = []
    monkeypatch.setattr(pay_back, "ON_RESTORED", [lambda *a: restored.append(a[2])])
    scope, account, _, paid = _money(scratch)
    with session(scratch, scope) as db:
        _asked(db, scope, account, paid)
        made = _takes(db, scope, paid, "7000.00", loss=True)
        db.commit()
    with _person(scratch, scope) as db:
        value = ReversePostingGroupCommand(made, NOW, str(uuid4()))
        monkeypatch.setattr(
            "dotmac_billing.money_commands._person_may",
            lambda _db, _tenant, code: code != "billing.payout.unbook",
        )
        with pytest.raises(BillingRuleViolation) as refused, db.begin_nested():
            _ask_command(db, scope, "user", "billing.refund.reverse", value)
        assert refused.value.code == "billing.loss_unbook_not_yours"
        assert _given(db, scope, paid) == (6000, 1000, 0)
        monkeypatch.setattr(
            "dotmac_billing.money_commands._person_may", lambda *a: True
        )
        _ask_command(db, scope, "user", "billing.refund.reverse", value)
        assert _given(db, scope, paid) == (0, 0, 0)
        # nothing stands against it now: what the bounce marked is taken off
        assert restored == [paid]


def test_the_press_is_bound_to_the_request_that_stops(scratch, monkeypatch) -> None:
    monkeypatch.setattr(road, "_permitted", lambda *args: True)
    monkeypatch.setattr("dotmac_billing.money_commands._person_may", lambda *a: True)
    monkeypatch.setattr(booking, "_ledger", None)
    booking.bind_ledger(booking.OrderKeeper())
    scope, account, _, paid = _money(scratch)
    with session(scratch, scope) as db:
        first, _ = _asked(db, scope, account, paid, sent=False)
        db.commit()
    values = {"back": "7000", "why": "made up"}

    def shown(ctx) -> object:
        with (
            pytest.raises(PreviewAsked) as asked,
            asking(""),
            calculated(ctx, "bounced", str(paid), values, _bounce_works),
        ):
            pass
        return asked.value.preview

    with _person(scratch, scope) as db:
        ctx = _screen(db, scope)
        before = shown(ctx)
        assert any(
            row[0] == "A request to pay back stops" for row in before.worked.rows
        )
        # the same words, but another request: the old seal saves nothing
        pay_back.cancel(
            db,
            scope,
            pay_back.CancelPayBack(
                billing_account_id=account,
                asked_group_id=first,
                occurred_at=BASE,
                source_ref=str(uuid4()),
            ),
        )
        _asked(db, scope, account, paid, sent=False)
        with (
            pytest.raises(PreviewAsked) as again,
            db.begin_nested(),
            asking(before.seal),
            calculated(ctx, "bounced", str(paid), values, _bounce_works),
        ):
            _bounce(ctx, paid, values)
        assert again.value.preview.worked.rows == before.worked.rows
        assert _given(db, scope, paid) == (0, 0, 0)
        with (
            asking(again.value.preview.seal),
            calculated(ctx, "bounced", str(paid), values, _bounce_works),
        ):
            _bounce(ctx, paid, values)
        assert _given(db, scope, paid) == (7000, 0, 0)


def _request_row(db, scope, account, paid, asked, request: str) -> None:
    """Money flows' own record of the request, as its press writes it."""
    db.add(
        CreditPayBack(
            id=UUID(request),
            tenant_id=scope.tenant_id,
            billing_account_id=account,
            payer_name="A Name",
            amount=Decimal("4000"),
            currency="NGN",
            reason="made up",
            asked_by="person",
            asked_at=BASE,
            needs_second=False,
        )
    )
    db.add(
        CreditPayBackLine(
            tenant_id=scope.tenant_id,
            pay_back_id=UUID(request),
            settlement_id=paid,
            amount=Decimal("4000"),
            asked_group_id=asked,
        )
    )
    db.flush()


def test_a_request_with_the_bank_is_marked_and_unmarked_again(
    scratch, monkeypatch
) -> None:
    # the bank file is Banking's: here it only says the request is in one
    monkeypatch.setattr(flows_pay_back, "_may_be_with_bank", lambda *a: True)
    _books_kept(monkeypatch)
    scope, account, _, paid = _money(scratch)
    with session(scratch, scope) as db:
        asked, request = _asked(db, scope, account, paid, sent=False)
        _request_row(db, scope, account, paid, asked, request)
        made = _takes(db, scope, paid, "7000.00", loss=True)
        assert _marks(db, request)[0] is not None
        assert not pay_back.reversed_already(db, scope, asked)
        assert _given(db, scope, paid) == (6000, 1000, 0)
        db.commit()
    with _person(scratch, scope) as db:
        _reverse(db, scope, made)
        assert _marks(db, request) == (None, None)


def _marks(db, request: str) -> tuple[object, object]:
    """When the request's line and the request were marked as bounced."""
    line = db.scalar(
        sa.select(CreditPayBackLine).where(
            CreditPayBackLine.pay_back_id == UUID(request)
        )
    )
    return line.bounced_at, db.get_one(CreditPayBack, UUID(request)).bounced_at


def test_a_mark_goes_when_nothing_is_owed_or_lost_though_returns_stand(
    scratch, monkeypatch
) -> None:
    monkeypatch.setattr(flows_pay_back, "_may_be_with_bank", lambda *a: True)
    _books_kept(monkeypatch)
    scope, account, _, paid = _money(scratch)
    with session(scratch, scope) as db:
        asked, request = _asked(db, scope, account, paid, sent=False)
        _request_row(db, scope, account, paid, asked, request)
        failed = _takes(db, scope, paid, "3000.00", how="gave_back")
        small = _takes(db, scope, paid, "1000.00", how="gave_back", beside=(failed,))
        _takes(db, scope, paid, "5000.00", loss=True, beside=(failed, small))
        assert _marks(db, request) != (None, None)
        db.commit()
    with _person(scratch, scope) as db:
        _reverse(db, scope, failed)
        # 4,000 with the bank, 1,000 and 5,000 taken: all of it is in 10,000
        assert _given(db, scope, paid) == (6000, 0, 0)
        assert _marks(db, request) == (None, None)
