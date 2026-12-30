"""A provider's answer about our reference, with the faults planted: late,
paid twice, a slip for the same money, a refund that is not the one ordered."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.models import Tenant
from dotmac_kernel.money import Money, currency
from dotmac_kernel.settings_models import DomainSetting
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_money_flows import settle as _purposes_owner  # noqa: F401
from dotmac_payments import models, provider, reports
from dotmac_payments.contracts import (
    ConfirmationSource,
    Conflict,
    RecordConfirmation,
)
from dotmac_payments.models import TENANT_TABLES
from dotmac_payments.service import record_confirmation
from sqlalchemy import create_engine, event, func, select
from sqlalchemy.orm import Session

TENANT = uuid.uuid4()
SCOPE = TenantScope(TENANT)
NGN = currency("NGN")
STANDS = timedelta(days=7)
SUM = Money.of(Decimal("150.00"), NGN)
CONNECTION = uuid.uuid4()


@pytest.fixture
def db() -> Iterator[Session]:
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_payments": None}},
    )
    DomainSetting.__table__.create(engine)  # the company's zone
    Tenant.__table__.create(engine)
    for name in TENANT_TABLES:
        models.metadata_table(name).create(engine)
    with Session(engine) as session:
        session.add(Tenant(id=TENANT, slug="a", name="A"))
        session.flush()
        yield session
    engine.dispose()


def _ask(db: Session, reference: str, channel: str = "ONLINE") -> uuid.UUID:
    return provider.open_provider_ask(
        db,
        scope=SCOPE,
        reference=reference,
        payer_reference="account:1",
        target_reference="invoice:1",
        pays_document=True,
        provider="PAYSTACK" if channel == "ONLINE" else "BANK",
        channel=channel,
        amount=SUM,
        connection_id=CONNECTION,
        live=True,
    )


def _answer(db: Session, reference: str, **more: object) -> provider.Taken:
    given: dict[str, object] = {
        "amount": SUM.amount,
        "currency_code": "NGN",
        "paid_at": datetime.now(UTC),
        "stands": STANDS,
        "same_payment": STANDS,
    }
    given.update(more)
    return provider.take_provider_answer(
        db,
        scope=SCOPE,
        reference=reference,
        **given,  # type: ignore[arg-type]
    )


def _slip(db: Session, reference: str, bank: str = "TRF-1") -> uuid.UUID:
    intent = _ask(db, reference, channel="TRANSFER")
    return provider.submit_slip(
        db,
        scope=SCOPE,
        intent_id=intent,
        amount=SUM,
        bank_reference=bank,
        document="file:1",
    )


def _confirmed(db: Session) -> int:
    return db.scalar(select(func.count()).select_from(models.PaymentConfirmation))


def test_the_same_answer_twice_confirms_once(db: Session) -> None:
    _ask(db, "a1")
    assert _answer(db, "a1").verdict == "paid"
    assert _answer(db, "a1").verdict == "already"
    assert _confirmed(db) == 1


def test_money_after_the_ask_stood_too_long_is_kept_as_late(db: Session) -> None:
    _ask(db, "a1")
    taken = _answer(db, "a1", paid_at=datetime.now(UTC) + STANDS + timedelta(days=1))
    assert taken.verdict == "late"
    assert _confirmed(db) == 1


def test_an_accepted_slip_makes_the_same_payment_worth_a_look(db: Session) -> None:
    proof = _slip(db, "slip-1")
    accepted = provider.accept_slip(
        db,
        scope=SCOPE,
        proof_id=proof,
        reviewer="staff",
        received_at=datetime.now(UTC),
        same_payment=STANDS,
    )
    assert accepted.verdict == "paid"
    _ask(db, "a1")
    taken = _answer(db, "a1")
    # taken at once; the typed reference has its own space beside the provider's
    assert (taken.verdict, taken.other_reference) == ("paid", "slip:TRF-1")
    assert _confirmed(db) == 2


def test_a_slip_after_the_provider_payment_is_taken_and_named(db: Session) -> None:
    _ask(db, "a1")
    _answer(db, "a1")
    proof = _slip(db, "slip-1")
    taken = provider.accept_slip(
        db,
        scope=SCOPE,
        proof_id=proof,
        reviewer="staff",
        received_at=datetime.now(UTC),
        same_payment=STANDS,
    )
    assert (taken.verdict, taken.other_reference) == ("paid", "a1")
    assert _confirmed(db) == 2


def test_money_entered_by_hand_makes_the_same_payment_worth_a_look(
    db: Session,
) -> None:
    intent = _ask(db, "hand-1", channel="TRANSFER")
    record_confirmation(
        db,
        scope=SCOPE,
        command=RecordConfirmation(
            intent_id=intent,
            source=ConfirmationSource.MANUAL,
            external_reference="bank-9",
            confirmed=SUM,
            observed_at=datetime.now(UTC),
        ),
    )
    _ask(db, "a1")
    taken = _answer(db, "a1")
    assert (taken.verdict, taken.other_reference) == ("paid", "bank-9")
    assert _confirmed(db) == 2


def test_another_currency_confirms_nothing_on_this_ask(db: Session) -> None:
    _ask(db, "a1")
    assert _answer(db, "a1", currency_code="USD").verdict == "currency_differs"
    assert _confirmed(db) == 0


@pytest.mark.parametrize("reference", ["a b", "a/b", "", "a'--"])
def test_a_reference_a_bank_would_change_is_refused(
    db: Session, reference: str
) -> None:
    with pytest.raises(Conflict):
        _ask(db, reference)


def test_the_sweep_asks_the_least_recently_asked_first(db: Session) -> None:
    _ask(db, "a1")
    _ask(db, "a2")
    provider.note_asked(db, scope=SCOPE, reference="a1", answered=False)
    window = {
        "opened_before": datetime.now(UTC) + timedelta(hours=1),
        "opened_after": datetime.now(UTC) - timedelta(days=1),
    }
    assert provider.asks_to_check(db, scope=SCOPE, **window) == ("a2", "a1")


def test_a_refund_nobody_ordered_is_for_a_person(db: Session) -> None:
    _ask(db, "a1")
    _answer(db, "a1")
    assert not provider.take_provider_refund(
        db,
        scope=SCOPE,
        reference="a1",
        failed=False,
        amount=Decimal("10.00"),
        currency_code="NGN",
        outcome_reference="rf-1",
        refund_reference=None,
        provider="PAYSTACK",
        connection_id=CONNECTION,
    )


def test_a_report_is_kept_once_and_ends_once(db: Session) -> None:
    said = reports.ProviderSaid("k", "dispute", "paystack", "a1", SUM.amount, "NGN")
    reports.record_provider_report(db, scope=SCOPE, said=said)
    reports.record_provider_report(db, scope=SCOPE, said=said)
    row = db.scalars(select(models.ProviderReport)).one()
    assert reports.provider_reported(db, scope=SCOPE, said_key="k") == ""
    end = {"report_id": row.id, "actor": "staff", "outcome": "done"}
    with pytest.raises(Conflict):
        reports.close_provider_report(db, scope=SCOPE, note=" ", **end)
    reports.close_provider_report(db, scope=SCOPE, note="seen", **end)
    with pytest.raises(Conflict):
        reports.close_provider_report(db, scope=SCOPE, note="again", **end)


@pytest.mark.parametrize(
    "kind", ["settle_failed", "unknown_reference", "currency_without_account"]
)
def test_money_on_no_account_is_never_just_closed(db: Session, kind: str) -> None:
    said = reports.ProviderSaid("k", kind, "paystack", "a1", SUM.amount, "NGN")
    reports.record_provider_report(db, scope=SCOPE, said=said)
    row = db.scalars(select(models.ProviderReport)).one()
    end = {"report_id": row.id, "actor": "staff", "note": "why"}
    for outcome in ("done", "not_ours", "sent_back", "same_payment"):
        with pytest.raises(Conflict):
            reports.close_provider_report(db, scope=SCOPE, outcome=outcome, **end)
    reports.close_provider_report(
        db, scope=SCOPE, outcome="sent_back", other_reference="rf-9", **end
    )
    assert row.other_reference == "rf-9"


def test_money_kept_without_an_ask_can_be_refunded_by_its_reference(
    db: Session,
) -> None:
    _ask(db, "a1")
    provider.keep_confirmation(
        db,
        scope=SCOPE,
        reference="a1",
        payer_reference="account:2",
        provider="PAYSTACK",
        amount=SUM,
        paid_at=datetime.now(UTC),
        connection_id=CONNECTION,
        live=True,
    )
    provider.keep_confirmation(
        db,
        scope=SCOPE,
        reference="a1",
        payer_reference="account:2",
        provider="PAYSTACK",
        amount=SUM,
        paid_at=datetime.now(UTC),
        connection_id=CONNECTION,
        live=True,
    )
    assert _confirmed(db) == 1
    kept = db.scalars(select(models.PaymentConfirmation)).one()
    assert kept.external_reference == "a1"


def test_payment_under_way_is_noted_and_never_undone(monkeypatch) -> None:
    from types import SimpleNamespace

    from dotmac_money_flows import provider_money

    ask = SimpleNamespace(connection_id=None, provider_state="")
    noted: list[str] = []
    monkeypatch.setattr(
        provider_money,
        "provider_ask",
        stand_in(provider_money.provider_ask, lambda db, **kw: ask),
    )
    monkeypatch.setattr(
        provider_money,
        "note_provider_state",
        stand_in(
            provider_money.note_provider_state,
            lambda db, **kw: noted.append(kw["state"]),
        ),
    )
    record = SimpleNamespace(tenant_id=uuid.uuid4(), installation_id=uuid.uuid4())
    for known, told in (("", "under_way"), ("paid", "failed")):
        ask.provider_state = known
        provider_money._note_state(
            None, record, SimpleNamespace(reference="r", state=told)
        )
    assert noted == ["under_way", "paid"]


def test_the_opened_reports_of_a_dispute_are_locked_in_order(db: Session) -> None:
    """C6 of the 188th: two at once must not wait on each other."""
    asked: list[str] = []

    def heard(conn, cursor, statement, *rest) -> None:  # type: ignore[no-untyped-def]
        asked.append(statement)

    event.listen(db.get_bind(), "before_cursor_execute", heard)
    reports.end_dispute_reports(
        db, scope=SCOPE, provider_ref="dispute:x:1", outcome="reported_again"
    )
    event.remove(db.get_bind(), "before_cursor_execute", heard)
    assert "ORDER BY provider_reports.id" in asked[0]
