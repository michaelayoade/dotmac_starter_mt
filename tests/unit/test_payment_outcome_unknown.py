"""A payment sent and not answered is "not known", never "failed": nothing is
asked again under a new reference until the provider or a person says.

Written, not run.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from dotmac_integration import payments as integration
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.money import Money, currency
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_money_flows import provider_money
from dotmac_payments import models, provider, references, reports
from sqlalchemy import select
from sqlalchemy.orm import Session

from tests.unit.test_payments_provider_answers import (
    SCOPE,
    STANDS,
    SUM,
    _answer,
    _ask,
)


def _report(db: Session) -> tuple[str, str | None]:
    row = db.scalars(select(models.ProviderReport)).one()
    return row.kind, row.outcome


def _unknown(db: Session, reference: str = "a1") -> None:
    """Noted, and shown to a person as the job does after its days."""
    provider.note_provider_state(db, scope=SCOPE, reference=reference, state="unknown")
    reports.record_provider_report(
        db,
        scope=SCOPE,
        said=reports.ProviderSaid(
            f"not_known:{reference}",
            "not_known",
            "PAYSTACK",
            reference,
            SUM.amount,
            "NGN",
        ),
    )


@pytest.mark.parametrize(
    ("state", "said"),
    [
        ("reconciliation_required", "unknown"),
        ("dead_letter", "failed"),
        ("pending", "waiting"),
        ("in_flight", "waiting"),
    ],
)
def test_only_a_certain_failure_reads_failed(state, said) -> None:
    assert integration._unfinished(state) == said


def test_nothing_new_is_asked_while_one_is_not_known(db) -> None:
    _ask(db, "a1")
    _unknown(db)
    assert _report(db) == ("not_known", None)
    with pytest.raises(provider.AskUnsettled):
        _ask(db, "a2")


def test_one_sent_without_an_answer_holds_before_it_is_noted(db) -> None:
    _ask(db, "a1")
    with pytest.raises(provider.AskUnsettled):
        provider.open_provider_ask(
            db,
            scope=SCOPE,
            reference="a2",
            payer_reference="account:1",
            target_reference="invoice:1",
            pays_document=True,
            provider="PAYSTACK",
            channel="ONLINE",
            amount=SUM,
            doubtful=lambda earlier: earlier == "a1",
        )


def test_unknown_then_paid(db) -> None:
    _ask(db, "a1")
    _unknown(db)
    assert _answer(db, "a1").verdict == "paid"
    provider.note_provider_state(db, scope=SCOPE, reference="a1", state="paid")
    kind, outcome = _report(db)
    assert (kind, outcome) == ("not_known", "booked_to_customer")


def test_unknown_then_failed(db) -> None:
    _ask(db, "a1")
    _unknown(db)
    provider.note_provider_state(db, scope=SCOPE, reference="a1", state="failed")
    assert _report(db) == ("not_known", "not_paid")
    _ask(db, "a2")


def test_an_answer_after_weeks(db) -> None:
    """100.00 asked, not known. Five weeks on, past the seven days asks stand,
    it is still asked about and not ended; the answer is then booked."""
    _ask(db, "a1")
    _unknown(db)
    later = datetime.now(UTC) + timedelta(days=35)
    window = {"opened_before": later, "opened_after": later - STANDS}
    assert provider.asks_to_check(db, scope=SCOPE, **window) == ("a1",)
    assert (
        provider.expire_old_asks(
            db, scope=SCOPE, opened_before=later - STANDS, now=later
        )
        == 0
    )
    assert _answer(db, "a1", paid_at=later, amount=Decimal("150.00")).verdict in (
        "paid",
        "late",
    )


def test_a_refund_that_is_not_known_is_never_failed_or_sent_again() -> None:
    """A refund goes out as any delivery: an unreadable answer holds it for
    asking or a person. No module sends one by itself today."""
    from dotmac_integration.retry import Outcome, OutcomeStatus, next_state

    outcome = Outcome(
        status=OutcomeStatus.RECONCILIATION_REQUIRED, error_code="timeout"
    )
    assert next_state(outcome, attempt_count=1) == "reconciliation_required"
    assert integration._unfinished("reconciliation_required") != "failed"


def test_only_the_same_thing_is_held_back(db) -> None:
    _ask(db, "a1")
    _unknown(db)
    provider.open_provider_ask(
        db,
        scope=SCOPE,
        reference="b1",
        payer_reference="account:1",
        target_reference="invoice:2",
        pays_document=True,
        provider="PAYSTACK",
        channel="ONLINE",
        amount=SUM,
    )


def test_it_is_listed_for_a_person_at_once(monkeypatch) -> None:
    ask = SimpleNamespace(
        provider_state="unknown",
        provider="PAYSTACK",
        requested=Money.of(Decimal("150.00"), currency("NGN")),
    )
    said: list = []
    monkeypatch.setattr(
        provider_money,
        "provider_ask",
        stand_in(provider_money.provider_ask, lambda db, **kw: ask),
    )
    monkeypatch.setattr(
        provider_money,
        "_say",
        stand_in(provider_money._say, lambda db, tenant, **kw: said.append(kw["kind"])),
    )
    provider_money._note_unknown(None, uuid4(), "a1")
    assert said == ["not_known"]


def test_not_known_there_twice_the_set_time_apart(monkeypatch) -> None:
    row = SimpleNamespace(not_there_at=None)
    monkeypatch.setattr(
        provider, "_intent_row", stand_in(provider._intent_row, lambda *a: row)
    )

    def ask(there: bool = False) -> bool:
        return provider.note_not_there(
            MagicMock(),
            scope=SCOPE,
            reference="a1",
            there=there,
            apart=timedelta(hours=24),
        )

    assert ask() is False
    assert ask() is False  # too soon
    row.not_there_at -= timedelta(hours=1)
    assert ask() is False  # an hour is no longer enough
    row.not_there_at -= timedelta(hours=23)
    assert ask() is True
    ask(there=True)
    assert row.not_there_at is None


@pytest.mark.parametrize(
    ("first_given_up", "other_given_up", "found"),
    [(True, False, "a2"), (False, True, "a2"), (False, False, "")],
)
def test_the_other_payment_of_a_given_up_ask_is_found(
    monkeypatch, first_given_up, other_given_up, found
) -> None:
    at = datetime.now(UTC)
    row = SimpleNamespace(
        id=1, target_reference="t", not_there_at=at if first_given_up else None
    )
    other = SimpleNamespace(reference="a2", not_there_at=at if other_given_up else None)
    monkeypatch.setattr(
        provider, "_intent_row", stand_in(provider._intent_row, lambda *a: row)
    )
    db = SimpleNamespace(scalars=lambda _q: [other])

    assert provider.asked_twice(db, scope=SCOPE, reference="a1") == found


def test_the_one_way_of_asking_passes_the_doubt_on(monkeypatch) -> None:
    given: dict = {}
    monkeypatch.setattr(
        provider_money,
        "usable_connection",
        stand_in(provider_money.usable_connection, lambda *a: MagicMock()),
    )
    monkeypatch.setattr(
        provider_money,
        "open_provider_ask",
        stand_in(provider_money.open_provider_ask, lambda db, **kw: given.update(kw)),
    )
    monkeypatch.setattr(
        provider_money,
        "start_ask",
        stand_in(provider_money.start_ask, lambda *a: uuid4()),
    )
    monkeypatch.setattr(
        provider_money,
        "payment_unknown",
        stand_in(provider_money.payment_unknown, lambda db, **kw: True),
    )
    provider_money.open_ask_for(
        None,
        uuid4(),
        account_id=uuid4(),
        target="invoice:1",
        amount=SUM,
        pays_document=True,
        payer_contact="someone@example.com",
    )
    assert given["doubtful"]("a1") is True


@pytest.mark.parametrize("given", [{}, {"why": "w"}, {"said_by": "s"}])
def test_an_unanswered_request_needs_a_reason_and_who(monkeypatch, given) -> None:
    row = SimpleNamespace(status="waiting", number="", detail={}, delivery_id=None)
    monkeypatch.setattr(references, "_locked", lambda ctx, one: row)
    monkeypatch.setattr(references, "_unanswered", lambda ctx, one: True)
    ctx = SimpleNamespace(db=MagicMock(), now=datetime.now(UTC))
    with pytest.raises(ConflictError):
        references.cancel(ctx, str(uuid4()), given)
    assert row.status == "waiting"
    references.cancel(ctx, str(uuid4()), {"why": "w", "said_by": "s"})
    assert (row.status, row.detail["said_by"]) == ("cancelled", "s")


def test_twice_not_there_frees_the_payer_and_the_report_says_so(db) -> None:
    """100.00 asked, not known, twice not there: a second payment may start and
    the list does not say the provider answered "failed" (D-2159)."""
    _ask(db, "a1")
    _unknown(db)
    provider.note_provider_state(
        db, scope=SCOPE, reference="a1", state=provider.NOT_THERE
    )
    assert _report(db) == ("not_known", "not_there")
    report = db.scalars(select(models.ProviderReport)).one()
    assert report.note == "The provider twice did not know it."
    _ask(db, "a2")


def test_asked_seven_days_from_the_second_time_then_ended(db) -> None:
    _ask(db, "a1")
    _unknown(db)
    intent = db.scalar(select(models.PaymentIntent))
    first = datetime.now(UTC) - timedelta(days=30)
    intent.opened_at = intent.not_there_at = first
    db.flush()
    assert provider.note_not_there(
        db, scope=SCOPE, reference="a1", there=False, apart=timedelta(hours=24)
    )
    provider.note_provider_state(
        db, scope=SCOPE, reference="a1", state=provider.NOT_THERE
    )
    day_six = datetime.now(UTC) + timedelta(days=6)
    window = {"opened_before": day_six, "opened_after": day_six - STANDS}
    assert provider.asks_to_check(db, scope=SCOPE, **window) == ("a1",)
    assert (
        provider.expire_old_asks(
            db, scope=SCOPE, opened_before=day_six - STANDS, now=day_six
        )
        == 0
    )
    day_eight = day_six + timedelta(days=2)
    assert (
        provider.expire_old_asks(
            db, scope=SCOPE, opened_before=day_eight - STANDS, now=day_eight
        )
        == 1
    )


@pytest.mark.parametrize("days", [1, 30])
def test_late_money_after_not_there_is_booked(db, days: int) -> None:
    _ask(db, "a1")
    provider.note_provider_state(
        db, scope=SCOPE, reference="a1", state=provider.NOT_THERE
    )
    when = datetime.now(UTC) + timedelta(days=days)
    assert _answer(db, "a1", paid_at=when).verdict in ("paid", "late")


def test_both_paid_after_not_there_is_told(db) -> None:
    _ask(db, "a1")
    _unknown(db)
    assert (
        provider.note_not_there(
            db, scope=SCOPE, reference="a1", there=False, apart=timedelta(0)
        )
        is False
    )
    provider.note_provider_state(
        db, scope=SCOPE, reference="a1", state=provider.NOT_THERE
    )
    _ask(db, "a2")
    assert _answer(db, "a2").verdict == "paid"
    assert _answer(db, "a1").verdict == "paid"
    assert provider.asked_twice(db, scope=SCOPE, reference="a1") == "a2"
