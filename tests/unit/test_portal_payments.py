"""A signed-in customer pays several invoices together: the same invoice is not
asked for twice under another name, and nothing is offered while the company's
switch is off.

Written, not run.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import pytest
from dotmac_billing import portal_payments
from dotmac_kernel.money import Money
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_money_flows import chosen, own_payments, pay_link
from dotmac_money_flows.provider_money import (
    BankLine,
    _theirs_on_line,
    bind_bank_lines,
)
from dotmac_payments import GetPaymentIntentV1, get_payment_intent_v1, provider
from dotmac_payments.models import PaymentTransferProof
from sqlalchemy import select
from sqlalchemy.orm import Session

from tests.unit.test_payments_provider_answers import (
    SCOPE,
    SUM,
    db,  # noqa: F401  the fixture
)

FIRST, SECOND, THIRD = uuid4(), uuid4(), uuid4()


def _alone(invoice) -> str:
    return f"{chosen.INVOICE_TARGET}{invoice}"


def _ask(db: Session, reference: str, target: str, invoices, **more) -> None:  # noqa: F811
    provider.open_provider_ask(
        db,
        scope=SCOPE,
        reference=reference,
        payer_reference="account:1",
        target_reference=target,
        pays_document=False,
        provider="PAYSTACK",
        channel="ONLINE",
        amount=SUM,
        connection_id=uuid4(),
        live=True,
        documents=invoices,
        also=tuple(_alone(each) for each in invoices),
        **more,
    )


def test_the_same_invoices_are_the_same_choice_in_any_order() -> None:
    account = uuid4()
    target = chosen.chosen_target(account, (FIRST, SECOND))
    assert target == chosen.chosen_target(account, (SECOND, FIRST, SECOND))
    assert target != chosen.chosen_target(account, (FIRST, THIRD))
    assert chosen.account_of_chosen(target) == account
    assert len(target) <= 160


def test_an_ask_keeps_the_invoices_it_holds(db) -> None:  # noqa: F811
    target = chosen.chosen_target(uuid4(), (FIRST, SECOND))
    _ask(db, "a1", target, (FIRST, SECOND))
    seen = get_payment_intent_v1(db, scope=SCOPE, query=GetPaymentIntentV1("a1"))
    assert set(seen.chosen_document_ids) == {FIRST, SECOND}
    (ask,) = provider.open_asks(
        db, scope=SCOPE, target_reference=_alone(FIRST), document_id=FIRST
    )
    assert ask.reference == "a1"


@pytest.mark.parametrize(
    ("state", "refusal"),
    [("unknown", provider.AskUnsettled), ("under_way", provider.AskUnderWay)],
)
def test_an_invoice_of_a_choice_is_not_asked_for_alone(db, state, refusal) -> None:  # noqa: F811
    _ask(db, "a1", chosen.chosen_target(uuid4(), (FIRST, SECOND)), (FIRST, SECOND))
    provider.note_provider_state(db, scope=SCOPE, reference="a1", state=state)
    with pytest.raises(refusal):
        _ask(db, "a2", _alone(FIRST), (FIRST,))


def test_a_choice_is_not_asked_while_one_of_it_was_just_started(db) -> None:  # noqa: F811
    _ask(db, "a1", _alone(FIRST), (FIRST,))
    since = datetime.now(UTC) - timedelta(minutes=30)
    with pytest.raises(provider.AskUnderWay):
        _ask(
            db,
            "a2",
            chosen.chosen_target(uuid4(), (FIRST, SECOND)),
            (FIRST, SECOND),
            since=since,
        )


def test_switched_off_the_portal_offers_nothing(monkeypatch) -> None:
    monkeypatch.setattr(own_payments, "resolve", lambda *a, **kw: False)
    offer = own_payments.PARTNER.target.offer(None, uuid4(), "NGN")
    assert offer == own_payments.PortalOfferV1()


def test_one_opened_meanwhile_is_not_asked_again(db) -> None:  # noqa: F811
    since = datetime.now(UTC) - timedelta(minutes=30)
    _ask(db, "a1", _alone(FIRST), (FIRST,))
    with pytest.raises(provider.AskBeingPaid):
        _ask(db, "a2", _alone(FIRST), (FIRST,), since=since, seen=())
    _ask(db, "a3", _alone(FIRST), (FIRST,), since=since, seen=("a1",))


def test_a_waiting_proof_is_seen_and_does_not_stop_a_second(db) -> None:  # noqa: F811
    def told(reference: str) -> None:
        intent = provider.open_provider_ask(
            db,
            scope=SCOPE,
            reference=reference,
            payer_reference="account:1",
            target_reference=_alone(FIRST),
            pays_document=True,
            provider="BANK",
            channel="TRANSFER",
            amount=SUM,
        )
        provider.submit_slip(
            db,
            scope=SCOPE,
            intent_id=intent,
            amount=SUM,
            bank_reference=reference,
            document="slip",
            sent_on=date(2027, 1, 2),
            sent_from=" Their Bank ",
        )

    told("slip-1")
    (ask,) = provider.open_asks(db, scope=SCOPE, target_reference=_alone(FIRST))
    assert ask.slip_since is not None
    (slip,) = db.scalars(select(PaymentTransferProof)).all()
    assert (slip.sent_on, slip.sent_from) == (date(2027, 1, 2), "Their Bank")
    told("slip-2")


def test_a_bank_line_that_names_someone_else_is_not_theirs() -> None:
    line = BankLine(date(2027, 1, 2), SUM, True, False, "Bola Ltd INV-9", "TRF12345")
    assert not _theirs_on_line(line, "TRF99999", ("Ada Stores", "C-0001"))
    assert _theirs_on_line(line, "trf12345", ("Ada Stores", "C-0001"))
    assert _theirs_on_line(line, "", ("Bola Ltd", "C-0002"))
    assert not _theirs_on_line(line, "", ())


def test_the_asks_of_many_invoices_are_read_together(db: Session) -> None:  # noqa: F811
    _ask(db, "r-one", _alone(FIRST), (FIRST,))
    _ask(db, "r-both", chosen.chosen_target(uuid4(), (FIRST, SECOND)), (FIRST, SECOND))
    found = provider.open_asks_many(
        db,
        scope=SCOPE,
        wanted=tuple((_alone(each), each) for each in (FIRST, SECOND, THIRD)),
    )
    assert [sorted(a.reference for a in asks) for asks in found] == [
        ["r-both", "r-one"],
        ["r-both"],
        [],
    ]


def test_an_invoice_asked_a_moment_ago_counts_as_started(
    db: Session,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(pay_link, "resolve", lambda *a, **kw: 15)
    _ask(db, "r-now", _alone(FIRST), (FIRST,))
    found = pay_link.started_lately(db, SCOPE.tenant_id, (FIRST, SECOND))
    assert found == frozenset({FIRST})


def test_a_bank_binding_without_the_words_is_refused_at_start() -> None:
    class Lines:
        def line(self, ctx, line_id):
            return None

    with pytest.raises(TypeError):
        bind_bank_lines(Lines())


@pytest.mark.parametrize(
    ("came", "asked", "free", "words"),
    [
        (400, 1000, 400, "less than this invoice"),
        (400, 1000, 0, ""),  # used elsewhere: the money isn't there any more
        (1000, 1000, 1000, ""),
    ],
)
def test_less_than_asked_is_said_while_the_money_is_unused(
    monkeypatch: pytest.MonkeyPatch, came, asked, free, words
) -> None:
    def money(value: int) -> Money:
        return Money.of(value, SUM.currency)

    class Payments:
        def received(self, _db, tenant_id, invoice_ids):
            return {FIRST: [(money(came), money(asked), ())]}

    monkeypatch.setattr(portal_payments, "_payments", Payments)
    monkeypatch.setattr(
        portal_payments,
        "_open_of",
        stand_in(portal_payments._open_of, lambda *a: money(1000)),
    )
    monkeypatch.setattr(
        portal_payments.holds,
        "free_money",
        stand_in(portal_payments.holds.free_money, lambda *a, **kw: free),
    )
    said = portal_payments._short(None, uuid4(), uuid4(), (FIRST,))
    assert words in said and bool(said) == bool(words)


def test_a_short_payment_for_several_says_which_is_paid_and_what_is_left(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def money(value: int) -> Money:
        return Money.of(value, SUM.currency)

    class Payments:
        def received(self, _db, tenant_id, invoice_ids):
            return {SECOND: [(money(1500), money(2000), (FIRST, SECOND))]}

    class Invoice:
        def __init__(self, number: str) -> None:
            self.document_number = number
            self.lifecycle = "issued"

    numbers = {FIRST: "INV-1", SECOND: "INV-2"}
    monkeypatch.setattr(portal_payments, "_payments", Payments)
    monkeypatch.setattr(
        portal_payments, "_invoice", lambda _db, _t, one: Invoice(numbers[one])
    )
    monkeypatch.setattr(
        portal_payments,
        "_open_of",
        lambda _db, _t, one: None if one == FIRST else money(1000),
    )
    monkeypatch.setattr(
        portal_payments.holds,
        "free_money",
        stand_in(portal_payments.holds.free_money, lambda *a, **kw: 500),
    )
    monkeypatch.setattr(
        portal_payments,
        "_credited",
        stand_in(portal_payments._credited, lambda *a: False),
    )
    said = portal_payments._short(None, uuid4(), uuid4(), (SECOND,))
    assert "Paid: INV-1." in said and "Still open: INV-2 (" in said
    assert "Unused on your account: " in said


@pytest.mark.parametrize(("free", "said"), [(1, True), (0, False)])
def test_a_late_second_payment_is_said_while_anything_is_unused(
    monkeypatch: pytest.MonkeyPatch, free, said
) -> None:
    paid = (Money.of(1000, SUM.currency), Money.of(1000, SUM.currency), ())

    class Payments:
        def received(self, _db, tenant_id, invoice_ids):
            return {FIRST: [paid, paid]}

    monkeypatch.setattr(portal_payments, "_payments", Payments)
    monkeypatch.setattr(
        portal_payments, "_open_of", stand_in(portal_payments._open_of, lambda *a: None)
    )
    monkeypatch.setattr(
        portal_payments.holds,
        "free_money",
        stand_in(portal_payments.holds.free_money, lambda *a, **kw: free),
    )
    assert bool(portal_payments._twice(None, uuid4(), uuid4(), FIRST)) is said


@pytest.mark.parametrize(
    ("lifecycle", "credited"), [("voided", False), ("issued", True)]
)
def test_a_withdrawn_or_credited_invoice_is_never_listed_as_paid(
    monkeypatch: pytest.MonkeyPatch, lifecycle, credited
) -> None:
    class Invoice:
        document_number = "INV-9"

    Invoice.lifecycle = lifecycle
    monkeypatch.setattr(
        portal_payments,
        "_invoice",
        stand_in(portal_payments._invoice, lambda *a: Invoice()),
    )
    monkeypatch.setattr(
        portal_payments, "_open_of", stand_in(portal_payments._open_of, lambda *a: None)
    )
    monkeypatch.setattr(
        portal_payments,
        "_credited",
        stand_in(portal_payments._credited, lambda *a: credited),
    )
    unused = Money.of(500, SUM.currency)
    said = portal_payments._of_chosen(None, uuid4(), (FIRST,), unused)
    assert "Paid: " not in said and "Withdrawn or credited: INV-9." in said


@pytest.mark.parametrize(
    ("said", "name", "theirs"),
    [
        ("Musawa stores", "Musa", False),
        ("from Musa", "Musa", False),
        ("Adamu Stores Ltd", "Adamu Stores", True),
        ("Adamu Storesman", "Adamu Stores", False),
        ("ref C-0001 rent", "C-0001", True),
        ("ref 900C00012 rent", "C-0001", False),
    ],
)
def test_a_name_is_on_the_line_as_whole_words_or_not_at_all(said, name, theirs):
    line = BankLine(date(2027, 1, 2), SUM, True, False, said, "")
    assert _theirs_on_line(line, "", (name,)) is theirs


@pytest.mark.parametrize(("beside", "said"), [(True, True), (False, False)])
def test_one_payment_that_paid_no_part_of_the_invoice_is_said(
    monkeypatch: pytest.MonkeyPatch, beside, said
) -> None:
    paid = (Money.of(1000, SUM.currency), Money.of(1000, SUM.currency), ())

    class Payments:
        def received(self, _db, tenant_id, invoice_ids):
            return {FIRST: [paid]}

        def beside(self, _db, tenant_id, invoice_id):
            return beside

    monkeypatch.setattr(portal_payments, "_payments", Payments)
    monkeypatch.setattr(
        portal_payments, "_open_of", stand_in(portal_payments._open_of, lambda *a: None)
    )
    monkeypatch.setattr(
        portal_payments.holds,
        "free_money",
        stand_in(portal_payments.holds.free_money, lambda *a, **kw: 1000),
    )
    assert bool(portal_payments._twice(None, uuid4(), uuid4(), FIRST)) is said
