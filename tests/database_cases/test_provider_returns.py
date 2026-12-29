"""Job P (MF02, MF03), Payments' side of the design's examples. Written, never
run.

What must stand: money a provider gave back is counted once however many
reports speak of it; a later word counts nothing until it is named; a failed
refund is brought back only as the return a payout took off; what was recorded
is never changed.

Modules: payments, billing, money flows, banking, accounting.
Stand-ins: the provider (its payments and words go to payments' own calls).
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_money_flows.payouts import record_payout
from dotmac_payments import (
    Payout,
    PayoutLine,
    account_answer,
    answer_account,
    may_be_taken_off,
    record_provider_payout,
)
from dotmac_payments.contracts import (
    ConfirmationSource,
    Conflict,
    OpenPaymentIntent,
    PaymentPurpose,
    RecordConfirmation,
)
from dotmac_payments.given_back import given_back
from dotmac_payments.models import (
    ProviderAccount,
    ProviderPayout,
    ProviderReport,
    ProviderReturn,
)
from dotmac_payments.money_checks import CHECKS
from dotmac_payments.payouts import (
    note_not_booked,
    payout_of,
    withdraw_provider_payout,
)
from dotmac_payments.provider import refund_word, take_provider_refund
from dotmac_payments.reports import (
    ProviderSaid,
    close_provider_report,
    record_provider_report,
)
from dotmac_payments.returns import (
    NewReturn,
    answer_report,
    end_return,
    failed_not_back,
    make_return,
    take_off,
    undo_failure,
)
from dotmac_payments.service import open_payment_intent, record_confirmation
from sqlalchemy import select, update
from sqlalchemy.exc import DBAPIError

from tests.database_cases.shared import needs
from tests.database_cases.test_payout_twice import PAID, _company, _naira

FIRST = UUID("5f0c1d5e-0000-4000-8000-00000000000a")
SECOND = UUID("5f0c1d5e-0000-4000-8000-00000000000b")
FOUR = Decimal("4000.00")
NONE = Decimal(0)


@pytest.fixture(autouse=True)
def composed() -> None:
    needs("payments", "billing", "money_flows", "banking", "accounting")


@pytest.fixture
def press(cast):  # type: ignore[no-untyped-def]
    made = _company(cast)

    @contextmanager
    def one():  # type: ignore[no-untyped-def]
        with made.cast.staff(made.admin, made.rights) as ctx:
            yield ctx.db, TenantScope(ctx.tenant_id), ctx.actor_id

    @contextmanager
    def context():  # type: ignore[no-untyped-def]
        with made.cast.staff(made.admin, made.rights) as ctx:
            yield ctx

    one.context = context  # type: ignore[attr-defined]
    return one


def _paid(press, reference: str, provider: str = "PAYSTACK") -> UUID:
    with press() as (db, scope, _):
        intent = open_payment_intent(
            db,
            scope=scope,
            command=OpenPaymentIntent(
                payer_reference="account:case",
                purpose=PaymentPurpose.ACCOUNT_CREDIT_DEPOSIT,
                requested=_naira(PAID),
                reference=f"{provider.lower()}-{reference}",
                provider_type=provider,
                channel="CARD",
            ),
        )
        intent.connection_id = FIRST
        return record_confirmation(
            db,
            scope=scope,
            command=RecordConfirmation(
                intent_id=intent.id,
                source=ConfirmationSource.PROVIDER_RECONCILIATION,
                external_reference=reference,
                confirmed=_naira(PAID),
            ),
        ).id


def _call(
    press,
    reference: str,
    refund: str,
    amount: Decimal = FOUR,
    *,
    failed: bool = False,
    connection: UUID = FIRST,
    provider: str = "PAYSTACK",
) -> UUID:
    """The signed call about a refund, and the report of it."""
    of = {"reference": reference, "provider": provider, "connection_id": connection}
    with press() as (db, scope, _):
        take_provider_refund(
            db,
            scope=scope,
            failed=failed,
            amount=amount,
            currency_code="NGN",
            outcome_reference=refund,
            refund_reference=None,
            **of,
        )
        word = refund_word(
            db,
            scope=scope,
            currency_code="NGN",
            outcome_reference=refund,
            paired=True,
            failed=failed,
            **of,
        )
        kind = "refund_failed" if failed else "refund"
        return _report(db, scope, kind, reference, amount, word, provider)


def _report(db, scope, kind, reference, amount, word=None, provider="PAYSTACK"):  # type: ignore[no-untyped-def]
    key = f"{kind}:{uuid4()}"
    record_provider_report(
        db,
        scope=scope,
        said=ProviderSaid(
            key,
            kind,
            provider,
            reference,
            amount,
            "NGN",
            connection_id=FIRST,
            outcome_id=None if word is None else word.outcome_id,
            provider_ref=None if word is None else word.provider_ref,
        ),
    )
    return db.scalar(
        select(ProviderReport.id).where(
            ProviderReport.tenant_id == scope.tenant_id,
            ProviderReport.said_key == key,
        )
    )


def _listed(press, reference: str, amount: Decimal = FOUR) -> UUID:
    with press() as (db, scope, _):
        return _report(db, scope, "refund", reference, amount)


def _gave_back(press, report: UUID, payment: UUID, amount: Decimal = FOUR) -> UUID:
    """Payments' side of "We gave this money back"."""
    with press() as (db, scope, actor):
        row = make_return(
            db,
            scope=scope,
            new=NewReturn(
                uuid4(),
                "PAYSTACK",
                "NGN",
                "gave_back",
                amount,
                confirmation_id=payment,
                connection_id=FIRST,
            ),
            actor=str(actor),
            why="seen on the provider's page",
        )
        _answer(db, scope, actor, report, "return:gave_back", row.id)
        return row.id


def _answer(db, scope, actor, report, answer, return_id):  # type: ignore[no-untyped-def]
    answer_report(
        db,
        scope=scope,
        report_id=report,
        answer=answer,
        return_id=return_id,
        actor=str(actor),
        why="case",
    )


def _same_one(press, report: UUID, return_id: UUID | None) -> None:
    with press() as (db, scope, actor):
        _answer(db, scope, actor, report, "return:same_one", return_id)


def _back(press, payment: UUID, before: datetime | None = None) -> Decimal:
    with press() as (db, scope, _):
        return given_back(db, scope.tenant_id, provider="PAYSTACK", before=before).get(
            payment, NONE
        )


@pytest.mark.parametrize("first", ["list", "call"])
def test_7_and_8_one_refund_said_twice_then_another(press, first: str) -> None:
    payment = _paid(press, "p-7")
    if first == "list":
        returned = _gave_back(press, _listed(press, "p-7"), payment)
        call = _call(press, "p-7", "RF-1")
        assert _back(press, payment) == FOUR  # counts nothing until named
        _same_one(press, call, returned)
    else:
        call = _call(press, "p-7", "RF-1")
        assert _back(press, payment) == FOUR
        returned = _gave_back(press, call, payment)
        _same_one(press, _listed(press, "p-7"), returned)
    assert _back(press, payment) == FOUR
    _call(press, "p-7", "RF-2")  # another refund id: nobody is asked
    assert _back(press, payment) == 2 * FOUR


def test_18_and_19_the_list_again_and_a_month_that_keeps_its_answer(press) -> None:
    payment = _paid(press, "p-19")
    returned = _gave_back(press, _listed(press, "p-19"), payment)
    call = _call(press, "p-19", "RF-1")
    _same_one(press, call, returned)
    linked = datetime.now(UTC)
    _same_one(press, call, None)  # unlinked
    unlinked = datetime.now(UTC)
    _same_one(press, call, returned)
    for moment in (linked, unlinked, None):
        assert _back(press, payment, moment) == FOUR
    second = _call(press, "p-19", "RF-2")
    _gave_back(press, second, payment)
    _listed(press, "p-19")  # a list report books nothing by itself
    assert _back(press, payment) == 2 * FOUR


def _took(press, reference: str, taken: Decimal, **more) -> UUID:  # type: ignore[no-untyped-def]
    with press() as (db, scope, _):
        return record_provider_payout(
            db,
            scope=scope,
            payout=Payout(
                "PAYSTACK",
                f"{reference}-{uuid4().hex[:8]}",
                "NGN",
                2 * PAID - taken,
                date.today(),
                (
                    PayoutLine(reference, PAID),
                    PayoutLine(f"other-{uuid4().hex[:8]}", PAID),
                ),
                taken,
                **more,
            ),
        )


def test_21_a_failure_is_not_given_another_returns_payout(press) -> None:
    one, two = _paid(press, "p-21a"), _paid(press, "p-21b")
    first = _gave_back(press, _call(press, "p-21a", "RF-1", PAID), one, PAID)
    second = _gave_back(press, _call(press, "p-21b", "RF-2", PAID), two, PAID)
    payout = _took(press, "p-21a", PAID, took_off=(second,))
    with press() as (db, scope, actor):
        end_return(
            db,
            scope=scope,
            return_id=first,
            ended_as="failed",
            actor=str(actor),
            why="the provider says it failed",
        )
        assert not failed_not_back(
            db, scope=scope, provider_type="PAYSTACK", currency_code="NGN"
        )
    assert _back(press, one) == NONE  # its "processed" stops counting
    with pytest.raises(Conflict), press() as (db, scope, _):
        take_off(db, scope=scope, return_id=first, payout_id=payout)


def test_a_failed_refund_is_brought_back_once_and_whole(press) -> None:
    payment = _paid(press, "p-13")
    returned = _gave_back(press, _call(press, "p-13", "RF-1", PAID), payment, PAID)
    first = _took(press, "p-13", PAID - FOUR)
    with press() as (db, scope, actor):
        end_return(
            db,
            scope=scope,
            return_id=returned,
            ended_as="failed",
            actor=str(actor),
            why="failed",
        )
    with pytest.raises(Conflict), press() as (db, scope, _):
        take_off(db, scope=scope, return_id=returned, payout_id=first)  # too little
    _paid(press, "p-13b")
    second = _took(press, "p-13b", PAID)
    with press() as (db, scope, _):
        take_off(db, scope=scope, return_id=returned, payout_id=second)
        [check] = [c for c in CHECKS if c.code == "payments.taken_off_not_back"]
        assert [row.amount for row in check.find(db, scope.tenant_id)] == [PAID]
    with pytest.raises(Conflict), press() as (db, scope, actor):
        withdraw_provider_payout(
            db, scope=scope, payout_id=second, actor_id=actor, why="typed wrongly"
        )
    with press() as (db, scope, _):
        third = record_provider_payout(
            db,
            scope=scope,
            payout=Payout(
                "PAYSTACK",
                "brings",
                "NGN",
                PAID,
                date.today(),
                (),
                brings_back=(returned,),
            ),
        )
        assert payout_of(db, scope=scope, payout_id=third).brought_back == PAID
        [check] = [c for c in CHECKS if c.code == "payments.taken_off_not_back"]
        assert not check.find(db, scope.tenant_id)
        [kept] = [c for c in CHECKS if c.code == "payments.payout_keeps_too_much"]
        assert third not in {UUID(row.record) for row in kept.find(db, scope.tenant_id)}


def test_22_another_provider_and_another_merchant_account(press) -> None:
    mine = _paid(press, "p-22")
    theirs = _paid(press, "p-22", "FLUTTERWAVE")
    _call(press, "p-22", "RF-B", provider="FLUTTERWAVE")
    assert _back(press, mine) == NONE
    _call(press, "p-22", "RF-S", connection=SECOND)
    assert _back(press, mine) == NONE
    with press() as (db, scope, _):
        found = given_back(db, scope.tenant_id, provider="FLUTTERWAVE")
        assert found == {theirs: FOUR}


@pytest.mark.parametrize(
    "kind", ["refund", "refund_to_check", "refund_failed", "dispute_ended"]
)
def test_money_given_back_is_not_just_closed(press, kind: str) -> None:
    _paid(press, "p-c")
    with press() as (db, scope, _):
        report = _report(db, scope, kind, "p-c", FOUR)
    for outcome in ("done", "sent_back", "not_ours", "same_payment", "not_paid"):
        with pytest.raises(Conflict), press() as (db, scope, actor):
            close_provider_report(
                db,
                scope=scope,
                report_id=report,
                actor=str(actor),
                note="seen",
                outcome=outcome,
                other_reference="x",
            )


def test_what_was_recorded_is_not_changed(press) -> None:
    payment = _paid(press, "p-r")
    returned = _gave_back(press, _listed(press, "p-r"), payment)
    payout = _took(press, "p-r", FOUR, took_off=(returned,))
    with pytest.raises(DBAPIError), press() as (db, _, _):
        db.execute(
            update(ProviderReturn)
            .where(ProviderReturn.id == returned)
            .values(amount=PAID)
        )
    # why a payout is not in the books can be written (pm_0021)
    with press() as (db, scope, _):
        note_not_booked(db, scope=scope, payout_id=payout, why="no posting rule")
    with press() as (db, _, _):
        assert db.get(ProviderPayout, payout).not_booked_why == "no posting rule"


def _ended_failed(press, return_id: UUID) -> None:
    with press() as (db, scope, actor):
        end_return(
            db,
            scope=scope,
            return_id=return_id,
            ended_as="failed",
            actor=str(actor),
            why="the provider says it failed",
        )


def _undone(press, return_id: UUID) -> None:
    with press() as (db, scope, actor):
        undo_failure(
            db,
            scope=scope,
            return_id=return_id,
            actor=str(actor),
            why="pressed by mistake",
        )


def test_a_failure_pressed_with_the_wrong_payout_is_taken_back_once(press) -> None:
    """C2 of the 188th: the wrong June payout can be withdrawn again, and no
    later payout brings back money that never left."""
    payment = _paid(press, "p-u")
    returned = _gave_back(press, _call(press, "p-u", "RF-1", PAID), payment, PAID)
    june = _took(press, "p-u", PAID, took_off=(returned,))
    _ended_failed(press, returned)
    failed_at = datetime.now(UTC)
    _undone(press, returned)
    with press() as (db, scope, actor):
        assert not failed_not_back(
            db, scope=scope, provider_type="PAYSTACK", currency_code="NGN"
        )
        withdraw_provider_payout(
            db, scope=scope, payout_id=june, actor_id=actor, why="typed wrongly"
        )
    # the provider's "processed" counts again; a month before reads as it was
    assert _back(press, payment) == PAID
    assert _back(press, payment, failed_at) == NONE
    with pytest.raises(Conflict):
        _undone(press, returned)
    again = _took(press, "p-u", PAID)
    with pytest.raises(Conflict), press() as (db, scope, _):
        take_off(db, scope=scope, return_id=returned, payout_id=again)
    with pytest.raises(Conflict), press() as (db, scope, _):
        record_provider_payout(
            db,
            scope=scope,
            payout=Payout(
                "PAYSTACK",
                "back",
                "NGN",
                PAID,
                date.today(),
                (),
                brings_back=(returned,),
            ),
        )


@pytest.mark.parametrize("column", ["ended_by", "ended_why", "undone_why"])
def test_who_ended_it_and_why_is_not_changed(press, column: str) -> None:
    payment = _paid(press, "p-h")
    returned = _gave_back(press, _listed(press, "p-h"), payment)
    _ended_failed(press, returned)
    _undone(press, returned)
    with pytest.raises(DBAPIError), press() as (db, _, _):
        db.execute(
            update(ProviderReturn)
            .where(ProviderReturn.id == returned)
            .values({column: "somebody else"})
        )


def test_a_payout_with_a_reference_two_accounts_used_waits(press) -> None:
    """C4 of the 188th: listed and not booked, until a person says."""
    _paid(press, "p-2a")
    with press() as (db, scope, _):
        _report(db, scope, "another_account", "p-2a", PAID)
    with press.context() as ctx:
        payout = record_payout(
            ctx,
            Payout(
                "PAYSTACK",
                "two",
                "NGN",
                PAID - FOUR,
                date.today(),
                (PayoutLine("p-2a", PAID),),
            ),
        )
    with press() as (db, _, _):
        assert db.get(ProviderPayout, payout).not_booked_why == (
            "a payment in it was also reported by another merchant account"
        )


@pytest.mark.parametrize(
    "wrong",
    [
        {"connection_id": SECOND},
        {"amount": NONE},
        {"how": "gone"},
    ],
    ids=["another merchant account", "no money", "an unknown way"],
)
def test_a_return_that_cannot_be_is_refused_in_words(press, wrong) -> None:
    """C6 of the 188th."""
    payment = _paid(press, "p-w")
    given = {
        "how": "gave_back",
        "amount": FOUR,
        "confirmation_id": payment,
        "connection_id": FIRST,
        **wrong,
    }
    with pytest.raises(Conflict), press() as (db, scope, actor):
        make_return(
            db,
            scope=scope,
            new=NewReturn(uuid4(), "PAYSTACK", "NGN", **given),
            actor=str(actor),
            why="case",
        )


@pytest.mark.parametrize("changed", [{"failed": True}, {"connection_id": None}])
def test_the_same_id_again_with_another_meaning_is_refused(press, changed) -> None:
    payment = _paid(press, "p-rep")
    one = NewReturn(
        uuid4(),
        "PAYSTACK",
        "NGN",
        "gave_back",
        FOUR,
        confirmation_id=payment,
        connection_id=FIRST,
    )
    with press() as (db, scope, actor):
        make_return(db, scope=scope, new=one, actor=str(actor), why="case")
        assert make_return(db, scope=scope, new=one, actor=str(actor), why="case")
    with pytest.raises(Conflict), press() as (db, scope, actor):
        make_return(
            db,
            scope=scope,
            new=replace(one, **changed),
            actor=str(actor),
            why="case",
        )


def _may(press, payout: UUID) -> Decimal:
    with press() as (db, scope, _):
        return may_be_taken_off(db, scope=scope, payout_id=payout)


def test_what_is_above_the_payment_is_loss_and_may_be_taken_off(press) -> None:
    """10,000 paid, 4,000 refunded, then a dispute of 10,000 lost."""
    payment = _paid(press, "p-loss")
    _gave_back(press, _call(press, "p-loss", "RF-1"), payment)
    six = Decimal("6000.00")
    with press() as (db, scope, actor):
        make_return(
            db,
            scope=scope,
            new=NewReturn(
                uuid4(),
                "PAYSTACK",
                "NGN",
                "bank_took",
                six,
                FOUR,
                confirmation_id=payment,
                connection_id=FIRST,
            ),
            actor=str(actor),
            why="the dispute was lost",
        )
    assert _back(press, payment) == PAID
    payout = _took(press, "p-loss", PAID + FOUR)
    assert _may(press, payout) == PAID + FOUR


def test_a_failed_refund_still_may_be_taken_off_by_its_payout(press) -> None:
    payment = _paid(press, "p-may")
    returned = _gave_back(press, _call(press, "p-may", "RF-1", PAID), payment, PAID)
    june = _took(press, "p-may", PAID, took_off=(returned,))
    _ended_failed(press, returned)
    assert _back(press, payment) == NONE
    assert _may(press, june) == PAID
    with press() as (db, scope, _):
        july = record_provider_payout(
            db,
            scope=scope,
            payout=Payout(
                "PAYSTACK",
                "july",
                "NGN",
                PAID,
                date.today(),
                (),
                brings_back=(returned,),
            ),
        )
    # brought back: June's netting stays explained, and nothing is left over
    assert _may(press, june) == PAID
    assert _may(press, july) == NONE


def test_money_of_another_account_ends_only_as_same_or_sent_back(press) -> None:
    _paid(press, "p-2c")
    with press() as (db, scope, _):
        one = _report(db, scope, "another_account", "p-2c", PAID)
        two = _report(db, scope, "another_account", "p-2c", PAID)
    for outcome in ("done", "not_ours"):
        with pytest.raises(Conflict), press() as (db, scope, actor):
            close_provider_report(
                db,
                scope=scope,
                report_id=one,
                actor=str(actor),
                note="seen",
                outcome=outcome,
            )
    for report, outcome in ((one, "same_payment"), (two, "sent_back")):
        with press() as (db, scope, actor):
            close_provider_report(
                db,
                scope=scope,
                report_id=report,
                actor=str(actor),
                note="seen",
                outcome=outcome,
                other_reference="x",
            )


def test_an_unnamed_deduction_is_claimed_by_no_return_by_itself(press) -> None:
    """Codex, finding 11: two refunds of 10,000, one deduction nobody named. A
    person says which return it was; the payout said again, the returns left
    out, answers the same and changes nothing."""
    one, two = _paid(press, "p-11a"), _paid(press, "p-11b")
    first = _gave_back(press, _call(press, "p-11a", "RF-1", PAID), one, PAID)
    _gave_back(press, _call(press, "p-11b", "RF-2", PAID), two, PAID)
    said = Payout(
        "PAYSTACK",
        "unnamed",
        "NGN",
        PAID,
        date.today(),
        (PayoutLine("p-11a", PAID), PayoutLine("other-11", PAID)),
        PAID,
    )
    with press() as (db, scope, _):
        payout = record_provider_payout(db, scope=scope, payout=said)
    _ended_failed(press, first)
    with press() as (db, scope, _):
        assert not failed_not_back(
            db, scope=scope, provider_type="PAYSTACK", currency_code="NGN"
        )
        assert record_provider_payout(db, scope=scope, payout=said) == payout
        assert db.get(ProviderReturn, first).taken_off_in is None
    with press() as (db, scope, _):  # the person says it was this one
        take_off(db, scope=scope, return_id=first, payout_id=payout)
    with press() as (db, scope, _):
        assert record_provider_payout(db, scope=scope, payout=said) == payout
        assert db.get(ProviderReturn, first).taken_off_in == payout


def test_given_back_through_the_accounts_other_connection(press) -> None:
    """C6 of the 197th: refused while the other connection is not answered."""
    payment = _paid(press, "p-6")
    with press() as (db, scope, _):
        for connection, mark in ((FIRST, "one"), (SECOND, "two")):
            account_answer(
                db,
                scope=scope,
                provider="PAYSTACK",
                connection_id=connection,
                mark=mark,
                first=connection == FIRST,
            )

    def give_back() -> None:
        with press() as (db, scope, actor):
            make_return(
                db,
                scope=scope,
                new=NewReturn(
                    uuid4(),
                    "PAYSTACK",
                    "NGN",
                    "gave_back",
                    FOUR,
                    confirmation_id=payment,
                    connection_id=SECOND,
                ),
                actor=str(actor),
                why="case",
            )

    with pytest.raises(Conflict):
        give_back()
    with press() as (db, scope, actor):
        question = db.scalar(
            select(ProviderAccount.id).where(ProviderAccount.connection_id == SECOND)
        )
        answer_account(
            db,
            scope=scope,
            account_id=question,
            answer="same",
            actor=str(actor),
            why="same account",
        )
    give_back()
    assert _back(press, payment) == FOUR
