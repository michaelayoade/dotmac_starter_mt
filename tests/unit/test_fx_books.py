"""The rate a document is kept at, and which rate the books take."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import timedelta
from decimal import Decimal

import pytest
from dotmac_fx_policy import books, rates
from dotmac_fx_policy.models import FXRateDetermination
from dotmac_fx_policy.settings import BOOKS_SOURCE, DOMAIN
from dotmac_kernel import contributions
from dotmac_kernel import rates as rate_book
from dotmac_kernel.audit import AuditEvent
from dotmac_kernel.contributions import LoadedModules
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.settings_models import DomainSetting
from sqlalchemy import select
from sqlalchemy.orm import Session

from tests.unit.test_fx_rates import TENANT, TODAY, db

__all__ = ["db"]


@pytest.fixture(autouse=True)
def bound(db: Session) -> Iterator[None]:
    AuditEvent.__table__.create(db.get_bind(), checkfirst=True)
    held = list(rate_book._BOOK)
    rate_book.bind_rate_book(books.BOOK)
    yield
    rate_book._BOOK[:] = held


def _keep(db: Session, base: str, quote: str, rate: str, back: int = 0, **how: str):
    rates.keep(
        db,
        tenant_id=TENANT,
        base=base,
        quote=quote,
        rate=rate,
        day=TODAY - timedelta(days=back),
        source_code=how.get("source", rates.MANUAL),
        reference=f"test:{uuid.uuid4()}",
    )


def _document(db: Session, given: str | None = None, reason: str = ""):
    return rate_book.document_rate(
        db,
        TENANT,
        "USD",
        TODAY,
        to="EUR",
        actor_id=str(uuid.uuid4()),
        document=("journal", uuid.uuid4()),
        given=None if given is None else Decimal(given),
        reason=reason,
    )


def test_the_newest_day_wins_in_either_direction(db: Session) -> None:
    _keep(db, "USD", "EUR", "0.5", back=2)
    _keep(db, "EUR", "USD", "4")
    assert _document(db) == Decimal("0.25")


def test_on_the_same_day_the_direct_rate_wins(db: Session) -> None:
    _keep(db, "USD", "EUR", "0.5")
    _keep(db, "EUR", "USD", "4")
    assert _document(db) == Decimal("0.5")


def test_the_books_take_only_the_chosen_source(db: Session) -> None:
    _keep(db, "USD", "EUR", "0.5", back=1)
    _keep(db, "USD", "EUR", "0.7", source=rates.FETCHED)
    db.add(
        DomainSetting(
            tenant_id=TENANT,
            domain=DOMAIN,
            key=BOOKS_SOURCE.key,
            value_type=BOOKS_SOURCE.value_type,
            value_text="by_hand",
            is_active=True,
        )
    )
    db.flush()
    assert _document(db) == Decimal("0.5")


def test_until_a_company_says_otherwise_only_rates_entered_by_hand_count(
    db: Session,
) -> None:
    _keep(db, "USD", "EUR", "0.5", back=1)
    _keep(db, "USD", "EUR", "0.7", source=rates.FETCHED)
    assert _document(db) == Decimal("0.5")


def test_asking_for_a_document_records_no_determination(db: Session) -> None:
    _keep(db, "USD", "EUR", "0.5")
    _document(db)
    assert db.scalar(select(FXRateDetermination)) is None


def test_no_usable_rate_refuses_in_words(db: Session) -> None:
    _keep(db, "USD", "EUR", "0.5", back=30)
    with pytest.raises(ConflictError, match="Exchange rates"):
        _document(db)


def test_another_rate_needs_the_right_and_a_reason(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    _keep(db, "USD", "EUR", "0.5")
    monkeypatch.setattr(rate_book, "_may", lambda *_: False)
    with pytest.raises(ConflictError, match="may not"):
        _document(db, "0.6", "bank's own")
    assert _document(db, "0.5") == Decimal("0.5")
    monkeypatch.setattr(rate_book, "_may", lambda *_: True)
    with pytest.raises(ConflictError, match="Say why"):
        _document(db, "0.6")
    assert _document(db, "0.6", "bank's own") == Decimal("0.6")


def test_with_the_rate_module_off_a_foreign_amount_is_refused(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    _keep(db, "USD", "EUR", "0.5")
    off = LoadedModules(frozenset(), frozenset({"fx_policy"}), frozenset())
    monkeypatch.setattr(contributions, "_loaded", off)
    for given in (None, "0.5", "9"):
        with pytest.raises(ConflictError, match="switched off"):
            _document(db, given, "a reason")
    with pytest.raises(ConflictError, match="switched off"):
        rate_book.day_rate(db, TENANT, "USD", TODAY, to="EUR")
    # the company's own currency is not touched
    own = rate_book.document_rate(
        db,
        TENANT,
        "EUR",
        TODAY,
        to="EUR",
        actor_id=str(uuid.uuid4()),
        document=("journal", uuid.uuid4()),
    )
    assert own is None
    monkeypatch.setattr(contributions, "_loaded", None)
    assert _document(db) == Decimal("0.5")
