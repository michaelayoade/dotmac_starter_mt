"""Reads over the append-only tax history, on the in-memory unit database.

Rows are inserted straight through the ORM models, as the migration/import role
does; the module itself offers no create function. Tenancy, the database
privileges and the append-only trigger are proven on PostgreSQL in
`tests/test_tax_history.py`.
"""

from __future__ import annotations

from dataclasses import fields
from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from dotmac_kernel.models import Base, Tenant
from dotmac_tax import (
    ListHistoricalTaxFilingsV1,
    ListHistoricalTaxTransactionsV1,
    SummarizeHistoricalTaxV1,
    TaxNotFound,
    TaxRuleViolation,
    list_historical_tax_filings,
    list_historical_tax_transactions,
    mask_tax_number,
    read_historical_counterparty_tax_number,
    summarize_historical_tax,
)
from dotmac_tax.history import HistoricalTaxSummaryRowV1
from dotmac_tax.models import (
    TENANT_MODELS,
    HistoricalTaxFiling,
    HistoricalTaxTransaction,
)
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from tests.unit import test_tax_service as helpers

RECORDED = datetime(2026, 1, 5, 9, tzinfo=UTC)
FULL_NUMBER = "TIN-123456789"


@pytest.fixture
def db() -> Session:
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_tax": None}},
    )
    Base.metadata.create_all(
        engine,
        tables=[Tenant.__table__, *(model.__table__ for model in TENANT_MODELS)],
    )
    session = Session(engine)
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _scope(db: Session) -> tuple[UUID, UUID, UUID]:
    tenant = helpers._tenant(db)
    _, jurisdiction, code = helpers._masters(db, tenant.id)
    db.flush()
    return tenant.id, jurisdiction.id, code.id


def _transaction(
    tenant_id: UUID,
    jurisdiction_id: UUID,
    code_id: UUID,
    *,
    record: str,
    occurred_on: date = date(2026, 1, 10),
    direction: str = "output",
    basis: str = "accrual",
    amount: str = "100.000000",
    tax_number: str | None = None,
    name: str | None = None,
    reporting_currency: str = "NGN",
    reporting_amount: str | None = None,
) -> HistoricalTaxTransaction:
    """Every NOT NULL column filled, as the real schema requires."""

    return HistoricalTaxTransaction(
        id=uuid4(),
        tenant_id=tenant_id,
        source_system="earlier-system",
        source_record_id=record,
        jurisdiction_id=jurisdiction_id,
        tax_code_id=code_id,
        occurred_on=occurred_on,
        direction=direction,
        recognition_basis_code=basis,
        source_type_label="INVOICE",
        document_kind="invoice",
        document_ref=f"doc-{record}",
        currency_code="NGN",
        base_amount=Decimal(amount),
        tax_rate=Decimal("0.07500000"),
        tax_amount=Decimal(amount) * Decimal("0.075"),
        recoverable_amount=Decimal("0"),
        non_recoverable_amount=Decimal(amount) * Decimal("0.075"),
        reporting_currency_code=reporting_currency,
        reporting_base_amount=Decimal(reporting_amount or amount),
        reporting_tax_amount=Decimal(reporting_amount or amount) * Decimal("0.075"),
        counterparty_ref="party-77" if name else None,
        counterparty_name=name,
        counterparty_tax_number=tax_number,
        source_recorded_at=RECORDED,
    )


def _filing(
    tenant_id: UUID,
    jurisdiction_id: UUID,
    *,
    record: str,
    start: date,
    end: date,
    kind: str = "",
    state: str = "open",
) -> HistoricalTaxFiling:
    return HistoricalTaxFiling(
        id=uuid4(),
        tenant_id=tenant_id,
        source_system="earlier-system",
        source_record_id=record,
        jurisdiction_id=jurisdiction_id,
        period_label=f"period {record}",
        frequency_code="monthly",
        period_start=start,
        period_end=end,
        return_kind_code=kind,
        state=state,
        source_state_label=state.upper(),
        source_recorded_at=RECORDED,
    )


def test_masking_shows_only_the_last_four_and_nothing_when_short() -> None:
    assert mask_tax_number(FULL_NUMBER) == "****6789"
    assert mask_tax_number("12345678") == "****5678"
    assert mask_tax_number("1234567") is None
    assert mask_tax_number("") is None
    assert mask_tax_number(None) is None
    assert "TIN-12345" not in (mask_tax_number(FULL_NUMBER) or "")


def test_list_masks_the_number_and_shows_the_name_only_here(db: Session) -> None:
    tenant, jurisdiction, code = _scope(db)
    db.add(
        _transaction(
            tenant,
            jurisdiction,
            code,
            record="a",
            tax_number=FULL_NUMBER,
            name="Sole Trader",
        )
    )
    db.add(_transaction(tenant, jurisdiction, code, record="b", tax_number="SHORT1"))
    db.flush()

    page = list_historical_tax_transactions(
        db, tenant_id=tenant, request=ListHistoricalTaxTransactionsV1()
    )

    by_record = {item.source_record_id: item for item in page.items}
    assert by_record["a"].counterparty_tax_number_masked == "****6789"
    assert by_record["a"].counterparty_name == "Sole Trader"
    assert by_record["b"].counterparty_tax_number_masked is None
    assert FULL_NUMBER not in repr(page)
    # Printing a row or a page must not show the other party (logs, error reports).
    for hidden in ("Sole Trader", "****6789", "party-77"):
        assert hidden not in repr(by_record["a"]), hidden
        assert hidden not in repr(page), hidden
    assert by_record["a"].counterparty_name == "Sole Trader"  # still readable
    assert "counterparty_tax_number" not in {
        item.name for item in fields(type(page.items[0]))
    }


def test_summary_carries_neither_name_nor_number_and_groups_by_month(
    db: Session,
) -> None:
    tenant, jurisdiction, code = _scope(db)
    db.add_all(
        [
            _transaction(
                tenant,
                jurisdiction,
                code,
                record="1",
                amount="100",
                tax_number=FULL_NUMBER,
                name="Sole Trader",
            ),
            _transaction(tenant, jurisdiction, code, record="2", amount="50"),
            _transaction(
                tenant,
                jurisdiction,
                code,
                record="3",
                amount="10",
                occurred_on=date(2026, 2, 1),
            ),
            _transaction(
                tenant, jurisdiction, code, record="4", amount="-20", direction="input"
            ),
        ]
    )
    db.flush()

    rows = summarize_historical_tax(
        db, tenant_id=tenant, request=SummarizeHistoricalTaxV1()
    )

    names = {item.name for item in fields(HistoricalTaxSummaryRowV1)}
    assert not {name for name in names if "name" in name or "tax_number" in name}
    assert FULL_NUMBER not in repr(rows) and "Sole Trader" not in repr(rows)
    january_output = next(
        row
        for row in rows
        if (row.direction, row.year, row.month) == ("output", 2026, 1)
    )
    assert (january_output.row_count, january_output.base_amount) == (2, Decimal("150"))
    input_row = next(row for row in rows if row.direction == "input")
    assert input_row.base_amount == Decimal("-20")  # negative amounts are kept
    assert len(rows) == 3

    # Reporting-currency totals are carried beside the recorded ones.
    assert january_output.reporting_currency_code == "NGN"
    assert january_output.reporting_base_amount == Decimal("150")
    assert january_output.reporting_tax_amount == Decimal("11.25")

    only_input = summarize_historical_tax(
        db, tenant_id=tenant, request=SummarizeHistoricalTaxV1(direction="input")
    )
    assert [row.direction for row in only_input] == ["input"]


def test_one_basis_word_is_kept_exactly_as_the_source_wrote_it(db: Session) -> None:
    tenant, jurisdiction, code = _scope(db)
    db.add(_transaction(tenant, jurisdiction, code, record="x", basis="Cash-Received"))
    db.flush()
    page = list_historical_tax_transactions(
        db,
        tenant_id=tenant,
        request=ListHistoricalTaxTransactionsV1(recognition_basis_code="Cash-Received"),
    )
    assert [item.recognition_basis_code for item in page.items] == ["Cash-Received"]
    none = list_historical_tax_transactions(
        db,
        tenant_id=tenant,
        request=ListHistoricalTaxTransactionsV1(recognition_basis_code="cash"),
    )
    assert none.items == ()


def test_lists_are_tenant_scoped_and_paged_with_a_bound_cursor(db: Session) -> None:
    tenant, jurisdiction, code = _scope(db)
    other_tenant, other_jurisdiction, other_code = _scope(db)
    for index in range(5):
        db.add(
            _transaction(
                tenant,
                jurisdiction,
                code,
                record=f"r{index}",
                occurred_on=date(2026, 1, 1 + index),
            )
        )
    db.add(_transaction(other_tenant, other_jurisdiction, other_code, record="other"))
    db.flush()

    first = list_historical_tax_transactions(
        db, tenant_id=tenant, request=ListHistoricalTaxTransactionsV1(page_size=2)
    )
    assert [item.source_record_id for item in first.items] == ["r0", "r1"]
    assert first.next_cursor is not None
    second = list_historical_tax_transactions(
        db,
        tenant_id=tenant,
        request=ListHistoricalTaxTransactionsV1(page_size=2, cursor=first.next_cursor),
    )
    assert [item.source_record_id for item in second.items] == ["r2", "r3"]
    third = list_historical_tax_transactions(
        db,
        tenant_id=tenant,
        request=ListHistoricalTaxTransactionsV1(page_size=2, cursor=second.next_cursor),
    )
    assert [item.source_record_id for item in third.items] == ["r4"]
    assert third.next_cursor is None

    # A cursor from one filter set is refused under another, and by another tenant.
    with pytest.raises(TaxRuleViolation):
        list_historical_tax_transactions(
            db,
            tenant_id=tenant,
            request=ListHistoricalTaxTransactionsV1(
                page_size=2, direction="input", cursor=first.next_cursor
            ),
        )
    with pytest.raises(TaxRuleViolation):
        list_historical_tax_transactions(
            db,
            tenant_id=other_tenant,
            request=ListHistoricalTaxTransactionsV1(cursor=first.next_cursor),
        )
    with pytest.raises(TaxRuleViolation):
        list_historical_tax_transactions(
            db,
            tenant_id=tenant,
            request=ListHistoricalTaxTransactionsV1(cursor="not-a-cursor"),
        )
    only_other = list_historical_tax_transactions(
        db, tenant_id=other_tenant, request=ListHistoricalTaxTransactionsV1()
    )
    assert [item.source_record_id for item in only_other.items] == ["other"]


def test_requests_refuse_unknown_direction_bad_range_and_bad_page_size() -> None:
    with pytest.raises(ValueError):
        ListHistoricalTaxTransactionsV1(direction="refund")
    with pytest.raises(ValueError):
        ListHistoricalTaxTransactionsV1(
            occurred_from=date(2026, 2, 1), occurred_to=date(2026, 1, 1)
        )
    with pytest.raises(ValueError):
        ListHistoricalTaxTransactionsV1(page_size=0)
    with pytest.raises(ValueError):
        ListHistoricalTaxFilingsV1(state="paid")


def test_the_full_number_is_returned_by_one_function_and_errors_hold_no_value(
    db: Session,
) -> None:
    tenant, jurisdiction, code = _scope(db)
    other_tenant, _, _ = _scope(db)
    row = _transaction(tenant, jurisdiction, code, record="n", tax_number=FULL_NUMBER)
    bare = _transaction(tenant, jurisdiction, code, record="m")
    db.add_all([row, bare])
    db.flush()

    assert (
        read_historical_counterparty_tax_number(
            db, tenant_id=tenant, transaction_id=row.id
        )
        == FULL_NUMBER
    )
    assert (
        read_historical_counterparty_tax_number(
            db, tenant_id=tenant, transaction_id=bare.id
        )
        is None
    )
    with pytest.raises(TaxNotFound) as refused:
        read_historical_counterparty_tax_number(
            db, tenant_id=other_tenant, transaction_id=row.id
        )
    assert FULL_NUMBER not in str(refused.value)


def test_filings_list_returns_returns_and_period_only_rows_by_overlap(
    db: Session,
) -> None:
    tenant, jurisdiction, _ = _scope(db)
    january = _filing(
        tenant,
        jurisdiction,
        record="p1",
        start=date(2026, 1, 1),
        end=date(2026, 1, 31),
    )
    february = _filing(
        tenant,
        jurisdiction,
        record="r2",
        start=date(2026, 2, 1),
        end=date(2026, 2, 28),
        kind="sales_tax",
        state="filed",
    )
    amendment = _filing(
        tenant,
        jurisdiction,
        record="r2a",
        start=date(2026, 2, 1),
        end=date(2026, 2, 28),
        kind="sales_tax",
        state="filed",
    )
    amendment.amends_filing_id = february.id
    db.add_all([january, february])
    db.flush()
    db.add(amendment)
    db.flush()

    everything = list_historical_tax_filings(
        db, tenant_id=tenant, request=ListHistoricalTaxFilingsV1()
    )
    assert {item.source_record_id for item in everything.items} == {"p1", "r2", "r2a"}
    february_only = list_historical_tax_filings(
        db,
        tenant_id=tenant,
        request=ListHistoricalTaxFilingsV1(
            period_from=date(2026, 2, 10), period_to=date(2026, 2, 12)
        ),
    )
    assert {item.source_record_id for item in february_only.items} == {"r2", "r2a"}
    filed = list_historical_tax_filings(
        db, tenant_id=tenant, request=ListHistoricalTaxFilingsV1(state="filed")
    )
    assert all(item.state == "filed" for item in filed.items)
    amended = next(item for item in filed.items if item.source_record_id == "r2a")
    assert amended.amends_filing_id == february.id
    assert amended.currency_code is None and amended.final_amount is None


def test_summary_keeps_each_reporting_currency_apart(db: Session) -> None:
    tenant, jurisdiction, code = _scope(db)
    db.add_all(
        [
            _transaction(tenant, jurisdiction, code, record="n", amount="100"),
            _transaction(
                tenant,
                jurisdiction,
                code,
                record="u",
                amount="100",
                reporting_currency="USD",
                reporting_amount="0.20",
            ),
        ]
    )
    db.flush()
    rows = summarize_historical_tax(
        db, tenant_id=tenant, request=SummarizeHistoricalTaxV1()
    )
    by_currency = {row.reporting_currency_code: row for row in rows}
    assert set(by_currency) == {"NGN", "USD"}
    assert by_currency["USD"].reporting_base_amount == Decimal("0.20")
    assert by_currency["NGN"].reporting_base_amount == Decimal("100")


def test_rows_of_a_period_with_no_return_list_on_their_own(db: Session) -> None:
    tenant, jurisdiction, _ = _scope(db)
    db.add_all(
        [
            _filing(
                tenant,
                jurisdiction,
                record="none",
                start=date(2026, 1, 1),
                end=date(2026, 1, 31),
            ),
            _filing(
                tenant,
                jurisdiction,
                record="ret",
                start=date(2026, 2, 1),
                end=date(2026, 2, 28),
                kind="sales_tax",
                state="filed",
            ),
        ]
    )
    db.flush()
    period_only = list_historical_tax_filings(
        db, tenant_id=tenant, request=ListHistoricalTaxFilingsV1(return_kind_code="")
    )
    assert [item.source_record_id for item in period_only.items] == ["none"]
    returned = list_historical_tax_filings(
        db,
        tenant_id=tenant,
        request=ListHistoricalTaxFilingsV1(return_kind_code="sales_tax"),
    )
    assert [item.source_record_id for item in returned.items] == ["ret"]
    # None means no filter; a blank-but-not-empty kind is still refused.
    assert (
        len(
            list_historical_tax_filings(
                db, tenant_id=tenant, request=ListHistoricalTaxFilingsV1()
            ).items
        )
        == 2
    )
    with pytest.raises(ValueError):
        ListHistoricalTaxFilingsV1(return_kind_code=" ")
