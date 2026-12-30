"""A provider that says "processed" and then "failed" of one refund, or the
other way round (D-1426), on 10,000 received. Written new, not run."""

from __future__ import annotations

import importlib
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.models import Tenant
from dotmac_kernel.money import Money, currency
from dotmac_money_flows import settle as _purposes_owner  # noqa: F401
from dotmac_payments import models, provider, provider_position
from dotmac_payments.contracts import CashOutcomeKind, ObserveCashOutcome
from dotmac_payments.given_back import given_back
from dotmac_payments.models import TENANT_TABLES
from dotmac_payments.refunds import observe_cash_outcome
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

TENANT = uuid.uuid4()
SCOPE = TenantScope(TENANT)
PAID = Decimal("10000.00")
CONNECTION = uuid.uuid4()


@pytest.fixture
def db() -> Iterator[Session]:
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_payments": None}},
    )
    Tenant.__table__.create(engine)
    for name in TENANT_TABLES:
        models.metadata_table(name).create(engine)
    with Session(engine) as session:
        session.add(Tenant(id=TENANT, slug="a", name="A"))
        session.flush()
        provider.open_provider_ask(
            session,
            scope=SCOPE,
            reference="a1",
            payer_reference="account:1",
            target_reference="invoice:1",
            pays_document=True,
            provider="PAYSTACK",
            channel="ONLINE",
            amount=Money.of(PAID, currency("NGN")),
            connection_id=CONNECTION,
            live=True,
        )
        provider.take_provider_answer(
            session,
            scope=SCOPE,
            reference="a1",
            amount=PAID,
            currency_code="NGN",
            paid_at=datetime.now(UTC),
            stands=timedelta(days=7),
            same_payment=timedelta(days=7),
        )
        yield session
    engine.dispose()


def _says(
    db: Session,
    refund: str,
    failed: bool,
    amount: Decimal = PAID,
    paired: bool = True,
):
    return provider.take_provider_refund(
        db,
        scope=SCOPE,
        reference="a1",
        failed=failed,
        amount=amount,
        currency_code="NGN",
        outcome_reference=refund,
        refund_reference=None,
        provider="PAYSTACK",
        connection_id=CONNECTION,
        paired=paired,
    )


def _doubt(db: Session, refund: str, paired: bool = True) -> str | None:
    return provider.refund_in_doubt(
        db,
        scope=SCOPE,
        reference="a1",
        provider="PAYSTACK",
        connection_id=CONNECTION,
        currency_code="NGN",
        outcome_reference=refund,
        paired=paired,
    )


def _back(db: Session) -> bool:
    return provider.taken_back_in_full(
        db, scope=SCOPE, provider="PAYSTACK", reference="a1"
    )


def _rows(db: Session) -> int:
    return db.scalar(select(func.count()).select_from(models.PaymentCashOutcome))


def test_failed_after_processed_is_kept_and_the_payment_counts_as_held(
    db: Session,
) -> None:
    _says(db, "rf-1", failed=False)
    assert _back(db)
    assert _says(db, "rf-1", failed=True) is False

    assert not _back(db)
    assert _rows(db) == 2


def test_each_word_twice_is_still_one_and_the_old_one_says_nothing(
    db: Session,
) -> None:
    _says(db, "rf-1", failed=False)
    _says(db, "rf-1", failed=True)

    assert _says(db, "rf-1", failed=True) is False
    assert _says(db, "rf-1", failed=False) is None
    assert not _back(db)
    assert _rows(db) == 2


def test_processed_after_failed_is_to_check_and_counts_nothing(db: Session) -> None:
    _says(db, "rf-1", failed=True)
    assert _doubt(db, "rf-1") is None
    assert _says(db, "rf-1", failed=False) is False

    assert _doubt(db, "rf-1") == "same"
    assert not _back(db)


def test_words_without_a_refund_of_one_amount_are_to_check(db: Session) -> None:
    half = Decimal("5000.00")
    _says(db, "msg-1", failed=True, amount=half, paired=False)
    _says(db, "msg-2", failed=False, amount=half, paired=False)
    _says(db, "msg-3", failed=False, amount=half, paired=False)

    assert _doubt(db, "msg-2", paired=False) == "alike"
    assert not _back(db)


def test_words_without_a_refund_of_other_amounts_stand(db: Session) -> None:
    _says(db, "msg-1", failed=True, amount=Decimal("4000.00"), paired=False)
    _says(db, "msg-2", failed=False, paired=False)

    assert _doubt(db, "msg-2", paired=False) is None
    assert _back(db)


def test_two_named_refunds_of_one_amount_are_not_in_doubt(db: Session) -> None:
    _says(db, "rf-1", failed=True)
    _says(db, "rf-2", failed=False)

    assert _doubt(db, "rf-2") is None
    assert _back(db)


def test_one_of_two_refunds_failing_leaves_part_of_the_money_held(
    db: Session,
) -> None:
    _says(db, "rf-1", failed=False, amount=Decimal("4000.00"))
    _says(db, "rf-2", failed=False, amount=Decimal("6000.00"))
    assert _back(db)
    _says(db, "rf-2", failed=True, amount=Decimal("6000.00"))

    assert not _back(db)


# D-1932: what the provider gave back, also what was refunded on its own page.


def _given(db: Session, before: datetime | None = None) -> Decimal:
    found = given_back(db, TENANT, provider="PAYSTACK", before=before)
    return sum(found.values(), Decimal(0))


def _charged_back(db: Session, amount: Decimal) -> None:
    held = db.scalars(select(models.PaymentConfirmation.id)).one()
    observe_cash_outcome(
        db,
        scope=SCOPE,
        command=ObserveCashOutcome(
            confirmation_id=held,
            kind=CashOutcomeKind.CHARGEBACK,
            amount=Money.of(amount, currency("NGN")),
            provider_type="PAYSTACK",
            outcome_reference="cb-1",
        ),
    )


def test_a_refund_nobody_ordered_here_counts_also_in_part(db: Session) -> None:
    _says(db, "rf-1", failed=False, amount=Decimal("4000.00"))

    assert _given(db) == Decimal("4000.00")


def test_a_failed_refund_and_one_in_doubt_count_nothing(db: Session) -> None:
    _says(db, "rf-1", failed=True)
    assert _given(db) == 0
    _says(db, "rf-1", failed=False)

    assert _given(db) == 0


def test_never_more_than_the_payment(db: Session) -> None:
    _says(db, "rf-1", failed=False)
    _says(db, "rf-2", failed=False)

    assert _given(db) == PAID


@pytest.mark.parametrize(
    ("refund", "chargeback", "counted"),
    [("4000.00", "6000.00", PAID), ("10000.00", "10000.00", PAID)],
)
def test_a_refund_and_a_chargeback_of_one_payment(
    db: Session, refund: str, chargeback: str, counted: Decimal
) -> None:
    _charged_back(db, Decimal(chargeback))
    _says(db, "rf-1", failed=False, amount=Decimal(refund))

    assert _given(db) == counted


def test_what_is_said_later_changes_no_past_month(db: Session) -> None:
    _says(db, "rf-1", failed=False)
    month_end = datetime.now(UTC)
    _says(db, "rf-1", failed=True)

    assert _given(db, before=month_end) == PAID
    assert _given(db) == 0


def test_the_comparison_leaves_out_a_refund_made_on_the_page(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    # the package's name is the function; the module is asked for by itself
    module = importlib.import_module("dotmac_payments.provider_position")
    monkeypatch.setattr(module, "company_zone", lambda db, t: UTC)
    _says(db, "rf-1", failed=False, amount=Decimal("4000.00"))

    found = provider_position(db, TENANT, "PAYSTACK", "NGN", datetime.now(UTC).date())

    assert found.given_back == Decimal("4000.00")


def test_a_failure_after_the_upgrade_finds_the_payment_that_holds_the_word(
    db: Session,
) -> None:
    """C5 of the 188th: kept before the step, so with no connection and its
    word under the bare id."""
    intent = db.scalar(select(models.PaymentIntent))
    paid = db.scalar(select(models.PaymentConfirmation.id))
    observe_cash_outcome(
        db,
        scope=SCOPE,
        command=ObserveCashOutcome(
            confirmation_id=paid,
            kind=CashOutcomeKind.REFUND_COMPLETED,
            amount=Money.of(PAID, currency("NGN")),
            provider_type="PAYSTACK",
            outcome_reference="rf-1",
            refund_reference="rf-1",
        ),
    )
    intent.connection_id = None
    db.flush()
    assert _back(db)

    assert _says(db, "rf-1", failed=True) is False
    assert not _back(db)
    assert _rows(db) == 2
    assert _doubt(db, "rf-1") == "same"
