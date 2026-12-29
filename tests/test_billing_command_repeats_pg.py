"""Every billing command asked twice: one key is one change.

For each command in the manifest, against PostgreSQL: the same key and content
gives the same answer, also with two at once, and the same key with other
content is refused. A new command has no case here and fails the first test.
Rights are tested elsewhere; here everyone may. Made-up figures. Not run yet.
"""

from __future__ import annotations

import threading
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from dotmac_billing import (
    account_holder,
    models,
    money_back,
    provider_losses,
    service,
    write_off,
)
from dotmac_billing.account_terms import RecordAccountTermsV1, RecordDefaultTermsV1
from dotmac_billing.commands import (
    AllocationCommand,
    ApplyAvailableCreditCommand,
    ApplyNonCashCredit,
    DeallocationCommand,
    ReduceNonCashCreditGrant,
    ReverseNonCashCreditApplication,
    ReversePostingGroupCommand,
    ReverseWithholdingDischarge,
)
from dotmac_billing.earmark_authority import ReleaseEarmarkV1
from dotmac_billing.earmark_contracts import (
    EarmarkSettlementV1,
    SettlementEarmarkTargetV1,
)
from dotmac_billing.earmarks import earmark_settlement, targets_of_claim
from dotmac_billing.manifest import COMMANDS
from dotmac_billing.money_commands import (
    BillingPorts,
    ChangeGift,
    ClaimWithholding,
    CloseAccount,
    CorrectHolder,
    CreditInvoice,
    GiveCustomer,
    GiveMoneyBack,
    OpenAccount,
    PassOnEarmarkV1,
    ReopenAccount,
    TakeBackWriteOff,
    VoidDocument,
    WriteOffInvoice,
    billing_commands,
)
from dotmac_billing.provider_losses import BookProviderLoss, TakeBackProviderLoss
from dotmac_kernel import commands as road
from dotmac_kernel.audit_record import set_audit_actor
from dotmac_kernel.commands import Key, run_command
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.idempotency import IdempotencyConflict
from dotmac_kernel.lists import STAFF, ListContext
from sqlalchemy import select

from tests import test_billing_isolation as billing
from tests import test_billing_withholding_frozen as frozen
from tests.billing_ask_fixtures import ACTOR
from tests.money_flows_fixtures import (
    BASE,
    new_scope,
    scratch_database,
    seed_account,
    seed_default_terms,
    seed_invoice,
    session,
)
from tests.test_billing_a11_primitives import _write_off
from tests.test_billing_public_invoice_authoring import Sources, _command
from tests.test_billing_settlement_earmarks import TrustedVerifier
from tests.test_billing_withholding_release_pg import (
    PERMS,
    _component_id,
    _release,
)

NOW = billing.NOW
money = billing._money
PORTS = BillingPorts(
    numbering=billing.NUMBERING,
    obligation_sources=Sources(),
    confirmation_evidence=frozenset({"provider_settled"}),
    permissions=PERMS,
    earmark_verifier=TrustedVerifier(),
)


@pytest.fixture(scope="module")
def scratch():
    with scratch_database() as urls:
        yield urls


@pytest.fixture(autouse=True)
def everyone_may(monkeypatch):
    monkeypatch.setattr(road, "_permitted", lambda *args: True)


# ── What a case needs ────────────────────────────────────────────────────────


def _account(db, scope):
    return seed_account(db, scope)


def _invoice(db, scope, account=None):
    account = account or _account(db, scope)
    return seed_invoice(db, scope, account, net="100.00", issued_at=BASE)


def _paid_in(db, scope, account, amount="120.00"):
    return service.accept_settlement(
        db,
        scope=scope,
        command=billing._settlement_command(
            account.id, scope=scope, source_key=str(uuid4()), amount=amount
        ),
        accepted_confirmation_evidence=PORTS.confirmation_evidence,
    )


def _spread(db, scope, account, invoice, amount="10.00"):
    return ApplyAvailableCreditCommand(
        account.id, invoice.id, money(amount), NOW, str(uuid4())
    )


def _allocated(db, scope):
    """An invoice with 50.00 of a payment on it."""
    account = _account(db, scope)
    settlement = _paid_in(db, scope, account)
    invoice = _invoice(db, scope, account)
    service.allocate_settlement(
        db,
        scope=scope,
        command=AllocationCommand(
            settlement.id, invoice.id, money("50.00"), NOW, str(uuid4())
        ),
    )
    row = models.AllocationEffect
    allocation = db.scalars(
        select(row).where(row.settlement_id == settlement.id)
    ).first()
    return settlement, allocation


def _grant(db, scope):
    account = _account(db, scope)
    invoice = _invoice(db, scope, account)
    grant = service.grant_non_cash_credit(
        db, scope=scope, command=_write_off(scope, account.id, invoice.id)
    )
    return account, invoice, grant


def _apply(scope, grant_id, invoice_id, amount="20.00"):
    return ApplyNonCashCredit(
        scope,
        grant_id,
        invoice_id,
        str(uuid4()),
        "finance",
        str(uuid4()),
        "v1",
        "finance:approver",
        "decision:2",
        NOW,
        amount=money(amount),
    )


def _held(db, scope):
    account = _account(db, scope)
    settlement = _paid_in(db, scope, account)
    command = _hold(scope, account.id, settlement.id)
    return earmark_settlement(db, scope=scope, command=command)


def _hold(scope, account_id, settlement_id, amount="30.00"):
    return EarmarkSettlementV1(
        scope=scope,
        billing_account_id=account_id,
        settlement_id=settlement_id,
        amount=money(amount),
        producer_ref="sales",
        targets=(
            SettlementEarmarkTargetV1("sales", "order", "o-1", "1", money(amount)),
        ),
        source_ref=str(uuid4()),
        occurred_at=NOW,
    )


def _claimed(db, scope):
    _, invoice_id, _ = frozen._invoice(db, scope, elected=True)
    service.claim_expected_withholding(
        db, scope=scope, document_id=invoice_id, actor_ref=ACTOR, occurred_at=NOW
    )
    row = models.WithholdingDischarge
    return db.scalars(select(row.id).where(row.document_id == invoice_id)).one()


# ── One case for each command: (the value, the same ask with other content) ──


def _open_account(db, scope):
    value = OpenAccount(f"ref-{uuid4()}", "NGN", 2, holder_name="A Name")
    return value, replace(value, external_account_ref=f"ref-{uuid4()}")


def _new_account(db, scope):
    return service.create_billing_account(
        db,
        scope=scope,
        external_account_ref=f"ref-{uuid4()}",
        currency="NGN",
        minor_units=2,
    )


def _close_account(db, scope):
    value = CloseAccount(_new_account(db, scope).id, BASE.date(), "made up")
    return value, replace(value, reason="another reason")


def _reopen_account(db, scope):
    account = _new_account(db, scope)
    account.closed_on = BASE.date()
    db.flush()
    value = ReopenAccount(account.id, "made up")
    return value, replace(value, reason="another reason")


def _give_customer(db, scope):
    # needs an assembly with customers composed, as billing.account.give_customer
    value = GiveCustomer(_new_account(db, scope).id, uuid4(), "made up")
    return value, replace(value, reason="another reason")


def _given_account(db, scope, *, sees_earlier):
    # needs an assembly with customers composed, as billing.account.give_customer
    account = _new_account(db, scope)
    value = GiveCustomer(account.id, uuid4(), "made up", sees_earlier=sees_earlier)
    account_holder.give_customer(db, scope, value)
    return account.id


def _take_back_customer(db, scope):
    value = ChangeGift(_given_account(db, scope, sees_earlier=False), "made up")
    return value, replace(value, reason="another reason")


def _show_from_gift(db, scope):
    value = ChangeGift(_given_account(db, scope, sees_earlier=True), "made up")
    return value, replace(value, reason="another reason")


def _correct_holder(db, scope):
    value = CorrectHolder(_new_account(db, scope).id, "A Name", None, "made up")
    return value, replace(value, holder_name="Another Name")


def _default_terms(db, scope):
    value = RecordDefaultTermsV1(
        scope=scope,
        effective_from=BASE + timedelta(days=1),
        contract_type="postpaid",
        period="monthly",
        postpaid_billing_timing="period_end",
        postpaid_grace=timedelta(days=3),
        actor_ref=ACTOR,
        reason="made up",
    )
    return value, replace(value, postpaid_grace=timedelta(days=4))


def _terms(db, scope):
    value = RecordAccountTermsV1(
        scope=scope,
        billing_account_id=_account(db, scope).id,
        effective_from=BASE + timedelta(days=1),
        actor_ref=ACTOR,
        reason="made up",
        contract_type="postpaid",
    )
    return value, replace(value, reason="made up again")


def _issue(db, scope):
    value = _command(_account(db, scope).id, scope)
    return value, replace(value, description="Other words")


def _draft(db, scope):
    command = billing._obligation_command(
        _account(db, scope).id, scope=scope, source_fact_id=str(uuid4())
    )
    obligation = service.accept_rated_obligation(
        db,
        scope=scope,
        command=command,
        accepted_source_kinds=frozenset({"recurring_charge_occurrence"}),
    )
    value = billing._draft_command(obligation.id)
    return value, replace(value, description="Other words")


def _post(db, scope):
    draft, _ = _draft(db, scope)
    document = service.create_draft_document(db, scope=scope, command=draft)
    value = billing._issue_command(document.id)
    return value, replace(value, correlation_id="other")


def _void(db, scope):
    value = VoidDocument(_invoice(db, scope).id, ACTOR, NOW, str(uuid4()))
    return value, replace(value, source_ref=str(uuid4()))


def _credit(db, scope):
    value = CreditInvoice(
        _invoice(db, scope).id, money("12.00"), NOW, str(uuid4()), "made up", ACTOR
    )
    return value, replace(value, total=money("24.00"))


def _receive(db, scope):
    value = billing._settlement_command(
        _account(db, scope).id, scope=scope, source_key=str(uuid4())
    )
    return value, replace(value, amount=money("121.00"))


def _payment_spread(db, scope):
    account = _account(db, scope)
    _paid_in(db, scope, account)
    value = _spread(db, scope, account, _invoice(db, scope, account))
    return value, replace(value, amount=money("11.00"))


def _earmark_hold(db, scope):
    account = _account(db, scope)
    value = _hold(scope, account.id, _paid_in(db, scope, account).id)
    return value, replace(value, producer_ref="other")


def _earmark_use(db, scope):
    account = _account(db, scope)
    settlement = _paid_in(db, scope, account)
    invoice = _invoice(db, scope, account)
    value = AllocationCommand(
        settlement.id, invoice.id, money("10.00"), NOW, str(uuid4())
    )
    return value, replace(value, amount=money("11.00"))


def _earmark_release(db, scope):
    held = _held(db, scope)
    value = ReleaseEarmarkV1(scope, held.earmark_id, money("10.00"), str(uuid4()), NOW)
    return value, replace(value, amount=money("11.00"))


def _earmark_pass_on(db, scope):
    held = _held(db, scope)
    target = targets_of_claim(db, scope, held.earmark_id)[0]
    value = PassOnEarmarkV1(
        scope,
        held.earmark_id,
        money("10.00"),
        target.source_system,
        target.source_kind,
        target.source_fact_id,
        str(uuid4()),
        NOW,
    )
    return value, replace(value, amount=money("11.00"))


def _take_back(db, scope):
    _, allocation = _allocated(db, scope)
    value = DeallocationCommand(allocation.id, money("10.00"), NOW, str(uuid4()))
    return value, replace(value, amount=money("11.00"))


def _invoice_write_off(db, scope):
    invoice = _invoice(db, scope, _account(db, scope))
    value = WriteOffInvoice(invoice.id, NOW, str(uuid4()), "made up", ACTOR)
    return value, replace(value, invoice_id=uuid4())


def _write_off_back(db, scope):
    invoice = _invoice(db, scope, _account(db, scope))
    grant = write_off.write_off(
        db,
        scope=scope,
        invoice_id=invoice.id,
        occurred_at=NOW,
        source_ref=str(uuid4()),
        actor_ref=ACTOR,
    )
    value = TakeBackWriteOff(grant, NOW, str(uuid4()), "made up", ACTOR)
    return value, replace(value, grant_id=uuid4())


def _give_back(db, scope):
    settlement = _paid_in(db, scope, _account(db, scope))
    value = GiveMoneyBack(
        settlement.id, money("10.00"), NOW, str(uuid4()), "made up", ACTOR
    )
    return value, replace(value, amount=money("11.00"))


def _bounce(db, scope):
    settlement = _paid_in(db, scope, _account(db, scope))
    value = GiveMoneyBack(
        settlement.id,
        money("10.00"),
        NOW,
        str(uuid4()),
        "made up",
        ACTOR,
        never_came_in=True,
    )
    return value, replace(value, amount=money("11.00"))


def _loss_booked(db, scope):
    value = BookProviderLoss(
        uuid4(), "paystack", "REF-1", "NGN", Decimal("10.00"), ACTOR
    )
    return value, replace(value, amount=Decimal("11.00"))


def _loss_taken_back(db, scope):
    said, _ = _loss_booked(db, scope)
    made = provider_losses.book(db, scope, said, NOW)
    value = TakeBackProviderLoss(made.id, NOW.date(), "made up")
    return value, replace(value, reason="another reason")


def _reverse_refund(db, scope):
    settlement = _paid_in(db, scope, _account(db, scope))
    group = money_back.give_money_back(
        db,
        scope=scope,
        settlement_id=settlement.id,
        amount=money("10.00"),
        occurred_at=NOW,
        source_ref=str(uuid4()),
        reason="made up",
        actor_ref=ACTOR,
        numbering=billing.NUMBERING,
    )
    value = ReversePostingGroupCommand(group, NOW, str(uuid4()))
    return value, replace(value, source_ref=str(uuid4()))


def _goodwill_give(db, scope):
    account = _account(db, scope)
    value = _write_off(scope, account.id, _invoice(db, scope, account).id)
    return value, replace(value, amount=money("110"))


def _goodwill_use(db, scope):
    _, invoice, grant = _grant(db, scope)
    value = _apply(scope, grant.grant_id, invoice.id)
    return value, replace(value, amount=money("21.00"))


def _goodwill_take_back(db, scope):
    _, invoice, grant = _grant(db, scope)
    used = service.apply_non_cash_credit(
        db, scope=scope, command=_apply(scope, grant.grant_id, invoice.id)
    )
    value = ReverseNonCashCreditApplication(
        scope,
        used.effect_id,
        str(uuid4()),
        "finance",
        str(uuid4()),
        "v1",
        "finance:approver",
        "decision:3",
        NOW,
        amount=money("5.00"),
    )
    return value, replace(value, amount=money("6.00"))


def _goodwill_reduce(db, scope):
    _, _, grant = _grant(db, scope)
    value = ReduceNonCashCreditGrant(
        scope,
        grant.grant_id,
        str(uuid4()),
        "finance",
        str(uuid4()),
        "v1",
        "finance:approver",
        "decision:4",
        NOW,
        amount=money("5.00"),
    )
    return value, replace(value, amount=money("6.00"))


def _tax_record(db, scope):
    account, invoice_id, _ = frozen._invoice(db, scope, elected=True)
    value = ClaimWithholding(account.id, invoice_id, NOW, str(uuid4()), ACTOR)
    return value, replace(value, source_ref=str(uuid4()))


def _tax_take_back(db, scope):
    value = ReverseWithholdingDischarge(
        scope,
        _claimed(db, scope),
        str(uuid4()),
        str(uuid4()),
        ACTOR,
        "made up",
        NOW,
    )
    return value, replace(value, source_ref=str(uuid4()))


def _tax_release(db, scope):
    account, invoice_id, _ = frozen._invoice(db, scope, elected=True)
    value = _release(scope, account, invoice_id, _component_id(db, invoice_id))
    return value, replace(value, reason="another reason")


CASES = {
    "billing.account.create": _open_account,
    "billing.account.close": _close_account,
    "billing.account.reopen": _reopen_account,
    "billing.account.give_customer": _give_customer,
    "billing.account.correct_holder": _correct_holder,
    "billing.account.take_back_customer": _take_back_customer,
    "billing.account.show_from_gift": _show_from_gift,
    "billing.terms.record_default": _default_terms,
    "billing.terms.record": _terms,
    "billing.invoice.issue": _issue,
    "billing.invoice.draft": _draft,
    "billing.invoice.post": _post,
    "billing.invoice.void": _void,
    "billing.invoice.credit": _credit,
    "billing.payment.receive": _receive,
    "billing.payment.spread": _payment_spread,
    "billing.earmark.hold": _earmark_hold,
    "billing.earmark.use": _earmark_use,
    "billing.earmark.release": _earmark_release,
    "billing.earmark.pass_on": _earmark_pass_on,
    "billing.payment.take_back": _take_back,
    "billing.invoice.write_off": _invoice_write_off,
    "billing.write_off.take_back": _write_off_back,
    "billing.payment.give_back": _give_back,
    "billing.payment.bounce": _bounce,
    "billing.refund.reverse": _reverse_refund,
    "billing.provider_loss.book": _loss_booked,
    "billing.provider_loss.take_back": _loss_taken_back,
    "billing.goodwill.give": _goodwill_give,
    "billing.goodwill.use": _goodwill_use,
    "billing.goodwill.take_back": _goodwill_take_back,
    "billing.goodwill.reduce": _goodwill_reduce,
    "billing.tax.record": _tax_record,
    "billing.tax.take_back": _tax_take_back,
    "billing.tax.release": _tax_release,
}


def test_every_command_has_a_case() -> None:
    assert set(CASES) == set(COMMANDS)


# ── The three rules ──────────────────────────────────────────────────────────


def _prepared(scratch, name):
    scope = new_scope(scratch)
    with session(scratch, scope) as db:
        seed_default_terms(db, scope, contract_type="postpaid")
        value, other = CASES[name](db, scope)
        db.commit()
    return scope, value, other


def _ask(db, scope, name, value, key):
    set_audit_actor(db, actor_type="user", actor_id=ACTOR)
    ctx = ListContext(
        db=db,
        tenant_id=scope.tenant_id,
        actor=None,
        actor_id=ACTOR,
        now=NOW,
        audience=STAFF,
    )
    command = billing_commands(PORTS)[name]
    return run_command(ctx, command, value, Key("message", key)).record_id


def _once(scratch, scope, name, value, key):
    # what only a person does is asked in no job; the rest runs as ever
    opened = (
        billing._session(scratch[1], scope)
        if billing_commands(PORTS)[name].person_only
        else session(scratch, scope)
    )
    with opened as db:
        made = _ask(db, scope, name, value, key)
        db.commit()
    return made


@pytest.mark.parametrize("name", sorted(CASES))
def test_the_same_ask_gives_the_same_answer(scratch, name) -> None:
    scope, value, _ = _prepared(scratch, name)
    first = _once(scratch, scope, name, value, "one")
    assert _once(scratch, scope, name, value, "one") == first


@pytest.mark.parametrize("name", sorted(CASES))
def test_the_same_key_with_other_content_is_refused(scratch, name) -> None:
    scope, value, other = _prepared(scratch, name)
    _once(scratch, scope, name, value, "one")
    with pytest.raises((ConflictError, IdempotencyConflict)):
        _once(scratch, scope, name, other, "one")


@pytest.mark.parametrize("name", sorted(CASES))
def test_two_at_once_change_once(scratch, name) -> None:
    scope, value, _ = _prepared(scratch, name)
    start = threading.Barrier(2)
    answers: list[object] = []

    def ask() -> None:
        start.wait(timeout=10)
        try:
            answers.append(_once(scratch, scope, name, value, "one"))
        except Exception as error:  # shown by the assertion
            answers.append(error)

    threads = [threading.Thread(target=ask) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert len(answers) == 2 and answers[0] == answers[1], answers
