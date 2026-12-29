"""The step for a person's word on a daily total (`ac_0032_total_counts`) on tables
that are filled: what stops it, by number, and what it leaves. PostgreSQL only.
Written new, not run."""

# ruff: noqa: F811 - pytest fixtures imported by name
from __future__ import annotations

import uuid
from decimal import Decimal

import pytest
from dotmac_accounting.contracts import (
    CreateJournal,
    JournalKind,
    JournalLineInput,
    SourceIdentity,
)
from dotmac_accounting.service import create_journal
from dotmac_kernel.cache import TenantScope
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from alembic import command
from tests.test_accounting_payables_isolation import (
    ACCOUNTING_VERSIONS,
    PAYABLES_VERSIONS,
    migrated_finance,
)
from tests.test_accounting_posted_content import NOW, _config, _context, _post, _seed

__all__ = ["migrated_finance"]

BEFORE = "ac_0031_check_moved"
AFTER = "ac_0032_total_counts"


def _versions():
    return _config(f"{ACCOUNTING_VERSIONS} {PAYABLES_VERSIONS}")


@pytest.fixture
def before(migrated_finance):
    """(admin, app, one company with books) at the step before."""
    admin, app = migrated_finance
    command.downgrade(_versions(), BEFORE)
    return admin, app, _seed(admin).tenant


def _entry(admin: str, tenant: uuid.UUID, number: str, kind: str, version: str) -> None:
    """100 posted for document "d" of ``kind``."""
    engine = create_engine(admin)
    with Session(engine) as db, db.begin():
        account = db.scalar(
            text("SELECT id FROM mod_accounting.accounts WHERE tenant_id = :t"),
            {"t": tenant},
        )
        journal = create_journal(
            db,
            scope=TenantScope(tenant),
            command=CreateJournal(
                number=number,
                kind=JournalKind.STANDARD,
                entry_date=NOW.date(),
                posting_date=NOW.date(),
                currency_code="NGN",
                exchange_rate=Decimal(1),
                description="A daily total",
                source=SourceIdentity(
                    "accounting" if kind == "total_difference" else "billing",
                    kind,
                    "d",
                    version,
                    "a" * 64,
                ),
                lines=(
                    JournalLineInput(account, debit=Decimal(100)),
                    JournalLineInput(account, credit=Decimal(100)),
                ),
            ),
            idempotency_key=f"create:{number}",
            idempotency_expires_at=None,
            recorded_at=NOW,
        )
        _post(db, tenant, journal.id)
    engine.dispose()


def _receipts(admin: str, tenant: uuid.UUID, count: int, word: str = "") -> None:
    engine = create_engine(admin)
    with engine.begin() as connection:
        for number in range(1, count + 1):
            connection.execute(
                text(
                    "INSERT INTO mod_accounting.received_totals (id, tenant_id, "
                    "sender, currency, number, documents, day, settled_how) VALUES "
                    "(:id, :t, 's', 'NGN', :n, 1, '2026-08-09', :word)"
                ),
                {"id": uuid.uuid4(), "t": tenant, "n": number, "word": word},
            )
    engine.dispose()


def _at(admin: str) -> tuple[bool, list[str]]:
    """(whether the step's columns are there, the words that are)."""
    engine = create_engine(admin)
    with engine.connect() as connection:
        there = connection.scalar(
            text(
                "SELECT count(*) FROM information_schema.columns WHERE table_schema "
                "= 'mod_accounting' AND table_name = 'received_totals' "
                "AND column_name = 'counts'"
            )
        )
        words = connection.scalars(
            text("SELECT DISTINCT settled_how FROM mod_accounting.received_totals")
        ).all()
    engine.dispose()
    return bool(there), list(words)


def test_filled_tables_come_through_and_a_word_needs_who_and_why(before) -> None:
    admin, app, tenant = before
    _entry(admin, tenant, "J-1", "daily_total", "book:1")
    _receipts(admin, tenant, 2)
    command.upgrade(_versions(), AFTER)
    engine = create_engine(app)
    change = "UPDATE mod_accounting.received_totals SET {} WHERE number = 1"
    with engine.connect() as connection, connection.begin():
        _context(connection, tenant)
        left = connection.execute(
            text(
                "SELECT counts, counts_by, entry_n FROM mod_accounting.received_totals"
            )
        ).all()
        assert left == [(None, "", None)] * 2
        for refused, why in (
            ("counts = true", "ck_received_totals_word_said"),
            ("counts = false, counts_by = 'user:a'", "ck_received_totals_word_said"),
            ("settled_how = 'stands'", "permission denied"),
        ):
            with pytest.raises(DBAPIError, match=why), connection.begin_nested():
                connection.execute(text(change.format(refused)))
        said = (
            "counts = true, counts_by = 'user:a', counts_at = now(), counts_why = 'x'"
        )
        assert connection.execute(text(change.format(said))).rowcount == 1
    engine.dispose()


def test_two_standing_entries_of_a_document_are_named(before) -> None:
    admin, _, tenant = before
    _entry(admin, tenant, "J-1", "daily_total", "book:1")
    _entry(admin, tenant, "J-2", "daily_total", "book:2")
    with pytest.raises(DBAPIError, match=r"2 posted book entries .*: J-1, J-2\."):
        command.upgrade(_versions(), AFTER)
    assert _at(admin)[0] is False


def test_an_entry_of_post_the_difference_is_named(before) -> None:
    admin, _, tenant = before
    _entry(admin, tenant, "J-9", "total_difference", "1")
    with pytest.raises(DBAPIError, match="1 posted entries .* stand: J-9"):
        command.upgrade(_versions(), AFTER)
    assert _at(admin)[0] is False


@pytest.mark.parametrize(
    "word", ["stands", "gone, entry J-4", "gone, back and left out", "entry J-4"]
)
def test_an_old_word_stops_it_and_is_turned_into_nothing(before, word) -> None:
    """One of them stood for opposite histories (Codex 2). Twelve: ten are named."""
    admin, _, tenant = before
    _receipts(admin, tenant, 12, word)
    with pytest.raises(DBAPIError, match="12 daily totals hold a word") as stopped:
        command.upgrade(_versions(), AFTER)
    assert str(stopped.value).count("NGN ") == 10
    assert _at(admin) == (False, [word])
