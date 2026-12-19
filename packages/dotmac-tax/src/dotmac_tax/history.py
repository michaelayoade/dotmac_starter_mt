"""Read-only access to the tax rows and filings of an earlier system.

The history is evidence. Nothing here writes, posts to a ledger, or touches a
live tax position, and there is deliberately NO create function: rows enter
through the migration/import role only (the tenant application role holds
SELECT alone, and the database refuses every update and delete).

Tax numbers are masked in every result. The one full number is returned by
`read_historical_counterparty_tax_number`; its caller must check permission
and audit the read. Names appear only in the detail list, never in the
summary. No error text carries a number or a name.
"""

from __future__ import annotations

import base64
import binascii
import json
from dataclasses import dataclass, field, fields
from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import and_, extract, func, or_, select
from sqlalchemy.orm import Session

from dotmac_tax.models import HistoricalTaxFiling, HistoricalTaxTransaction
from dotmac_tax.service import TaxNotFound, TaxRuleViolation

HISTORICAL_DIRECTIONS = (
    "output",
    "input",
    "withholding_payable",
    "withholding_receivable",
    "other_evidence",
)
HISTORICAL_FILING_STATES = ("open", "filed", "closed")
_MASK_PREFIX = "****"
_MASK_MINIMUM_LENGTH = 8
_MASK_VISIBLE = 4


def mask_tax_number(value: str | None) -> str | None:
    """Show only the last four characters, and nothing when shorter than eight."""

    if value is None or len(value) < _MASK_MINIMUM_LENGTH:
        return None
    return _MASK_PREFIX + value[-_MASK_VISIBLE:]


def _optional_text(value: str | None, label: str, maximum: int) -> None:
    if value is not None and (
        not isinstance(value, str)
        or not value.strip()
        or value != value.strip()
        or len(value) > maximum
    ):
        raise ValueError(
            f"{label} must be nonblank trimmed text of at most {maximum} characters"
        )


def _optional_uuid(value: UUID | None, label: str) -> None:
    if value is not None and not isinstance(value, UUID):
        raise ValueError(f"{label} must be a UUID")


def _optional_date(value: date | None, label: str) -> None:
    if value is not None and (
        not isinstance(value, date) or isinstance(value, datetime)
    ):
        raise ValueError(f"{label} must be a date")


def _check_range(start: date | None, end: date | None, label: str) -> None:
    if start is not None and end is not None and end < start:
        raise ValueError(f"{label} range ends before it starts")


def _check_direction(value: str | None) -> None:
    if value is not None and value not in HISTORICAL_DIRECTIONS:
        raise ValueError("direction is not a known historical tax direction")


@dataclass(frozen=True, slots=True, kw_only=True)
class ListHistoricalTaxTransactionsV1:
    """Filters for the detail list; ordered by date then identity."""

    jurisdiction_id: UUID | None = None
    tax_code_id: UUID | None = None
    direction: str | None = None
    recognition_basis_code: str | None = None
    occurred_from: date | None = None
    occurred_to: date | None = None
    page_size: int = 50
    cursor: str | None = None

    def __post_init__(self) -> None:
        if type(self.page_size) is not int or not 1 <= self.page_size <= 100:
            raise ValueError("page_size must be an integer between 1 and 100")
        _optional_text(self.cursor, "cursor", 1024)
        _optional_uuid(self.jurisdiction_id, "jurisdiction_id")
        _optional_uuid(self.tax_code_id, "tax_code_id")
        _check_direction(self.direction)
        _optional_text(self.recognition_basis_code, "recognition_basis_code", 100)
        _optional_date(self.occurred_from, "occurred_from")
        _optional_date(self.occurred_to, "occurred_to")
        _check_range(self.occurred_from, self.occurred_to, "occurred")


@dataclass(frozen=True, slots=True, kw_only=True)
class SummarizeHistoricalTaxV1:
    """Filters for the totals; the same filters as the list, without paging."""

    jurisdiction_id: UUID | None = None
    tax_code_id: UUID | None = None
    direction: str | None = None
    recognition_basis_code: str | None = None
    occurred_from: date | None = None
    occurred_to: date | None = None

    def __post_init__(self) -> None:
        _optional_uuid(self.jurisdiction_id, "jurisdiction_id")
        _optional_uuid(self.tax_code_id, "tax_code_id")
        _check_direction(self.direction)
        _optional_text(self.recognition_basis_code, "recognition_basis_code", 100)
        _optional_date(self.occurred_from, "occurred_from")
        _optional_date(self.occurred_to, "occurred_to")
        _check_range(self.occurred_from, self.occurred_to, "occurred")


@dataclass(frozen=True, slots=True, kw_only=True)
class ListHistoricalTaxFilingsV1:
    """Filters for the filing list; a period matches when it overlaps the range."""

    jurisdiction_id: UUID | None = None
    return_kind_code: str | None = None
    state: str | None = None
    period_from: date | None = None
    period_to: date | None = None
    page_size: int = 50
    cursor: str | None = None

    def __post_init__(self) -> None:
        if type(self.page_size) is not int or not 1 <= self.page_size <= 100:
            raise ValueError("page_size must be an integer between 1 and 100")
        _optional_text(self.cursor, "cursor", 1024)
        _optional_uuid(self.jurisdiction_id, "jurisdiction_id")
        if self.return_kind_code != "":  # exactly "" lists period-only rows
            _optional_text(self.return_kind_code, "return_kind_code", 100)
        if self.state is not None and self.state not in HISTORICAL_FILING_STATES:
            raise ValueError("state is not a known historical filing state")
        _optional_date(self.period_from, "period_from")
        _optional_date(self.period_to, "period_to")
        _check_range(self.period_from, self.period_to, "period")


@dataclass(frozen=True, slots=True)
class HistoricalTaxTransactionV1:
    """One history row. The tax number is masked; the name is shown here only."""

    tenant_id: UUID
    transaction_id: UUID
    source_system: str
    source_record_id: str
    jurisdiction_id: UUID
    tax_code_id: UUID
    occurred_on: date
    direction: str
    recognition_basis_code: str
    source_type_label: str
    document_kind: str
    document_ref: str
    document_line_ref: str | None
    document_number: str | None
    journal_ref: str | None
    counterparty_kind: str | None
    # Personal data stays out of repr, so a log line or error report cannot leak it.
    counterparty_ref: str | None = field(repr=False)
    counterparty_name: str | None = field(repr=False)
    counterparty_tax_number_masked: str | None = field(repr=False)
    currency_code: str
    base_amount: Decimal
    tax_rate: Decimal
    tax_amount: Decimal
    recoverable_amount: Decimal
    non_recoverable_amount: Decimal
    exchange_rate: Decimal | None
    reporting_currency_code: str
    reporting_base_amount: Decimal
    reporting_tax_amount: Decimal
    source_period_ref: str | None
    source_return_ref: str | None
    source_return_box: str | None
    source_marked_reported: bool | None
    source_recorded_at: datetime
    imported_at: datetime


@dataclass(frozen=True, slots=True)
class HistoricalTaxTransactionPageV1:
    items: tuple[HistoricalTaxTransactionV1, ...]
    next_cursor: str | None


@dataclass(frozen=True, slots=True)
class HistoricalTaxSummaryRowV1:
    """Totals for one code, direction, basis, month and currency pair. No names."""

    tax_code_id: UUID
    direction: str
    recognition_basis_code: str
    year: int
    month: int
    currency_code: str
    row_count: int
    base_amount: Decimal
    tax_amount: Decimal
    recoverable_amount: Decimal
    non_recoverable_amount: Decimal
    reporting_currency_code: str
    reporting_base_amount: Decimal
    reporting_tax_amount: Decimal


@dataclass(frozen=True, slots=True)
class HistoricalTaxFilingV1:
    tenant_id: UUID
    filing_id: UUID
    source_system: str
    source_record_id: str
    source_period_ref: str | None
    source_return_ref: str | None
    jurisdiction_id: UUID
    period_label: str
    frequency_code: str
    period_start: date
    period_end: date
    due_on: date | None
    extended_due_on: date | None
    return_kind_code: str
    state: str
    source_state_label: str
    currency_code: str | None
    output_tax: Decimal | None
    input_tax: Decimal | None
    net_tax: Decimal | None
    adjustment: Decimal | None
    final_amount: Decimal | None
    box_values: dict[str, object] | None
    filed_on: date | None
    filed_by_ref: str | None
    filing_reference: str | None
    paid_on: date | None
    payment_reference: str | None
    payment_journal_ref: str | None
    amends_filing_id: UUID | None
    amendment_reason: str | None
    source_recorded_at: datetime
    imported_at: datetime


@dataclass(frozen=True, slots=True)
class HistoricalTaxFilingPageV1:
    items: tuple[HistoricalTaxFilingV1, ...]
    next_cursor: str | None


def _require_tenant(tenant_id: UUID) -> None:
    if not isinstance(tenant_id, UUID):
        raise TaxRuleViolation("tenant_id must be a UUID")


def _encode_cursor(context: str, date_value: date, identity: UUID) -> str:
    return base64.urlsafe_b64encode(
        json.dumps(
            {"context": context, "after": [date_value.isoformat(), str(identity)]},
            separators=(",", ":"),
        ).encode()
    ).decode()


def _decode_cursor(cursor: str | None, context: str) -> tuple[date, UUID] | None:
    if cursor is None:
        return None
    try:
        payload = json.loads(base64.b64decode(cursor, altchars=b"-_", validate=True))
        if (
            not isinstance(payload, dict)
            or set(payload) != {"context", "after"}
            or payload["context"] != context
        ):
            raise ValueError("cursor context mismatch")
        after = payload["after"]
        if not isinstance(after, list) or len(after) != 2:
            raise ValueError("invalid cursor position")
        return date.fromisoformat(after[0]), UUID(after[1])
    except (ValueError, TypeError, binascii.Error, UnicodeError) as exc:
        raise TaxRuleViolation("invalid or mismatched historical cursor") from exc


def _cursor_context(name: str, tenant_id: UUID, request: object) -> str:
    # Filters bind the cursor to this query shape; it is not an authorization token.
    filters = {
        item.name: None
        if getattr(request, item.name) is None
        else str(getattr(request, item.name))
        for item in fields(request)  # type: ignore[arg-type]
        if item.name not in ("cursor", "page_size")
    }
    return json.dumps([name, str(tenant_id), filters], sort_keys=True)


def list_historical_tax_transactions(
    db: Session, *, tenant_id: UUID, request: ListHistoricalTaxTransactionsV1
) -> HistoricalTaxTransactionPageV1:
    """Page history rows for one tenant, oldest first."""

    _require_tenant(tenant_id)
    table = HistoricalTaxTransaction.__table__
    context = _cursor_context("historical-tax-transactions-v1", tenant_id, request)
    after = _decode_cursor(request.cursor, context)
    with db.no_autoflush:
        statement = select(table).where(table.c.tenant_id == tenant_id)
        if request.jurisdiction_id is not None:
            statement = statement.where(
                table.c.jurisdiction_id == request.jurisdiction_id
            )
        if request.tax_code_id is not None:
            statement = statement.where(table.c.tax_code_id == request.tax_code_id)
        if request.direction is not None:
            statement = statement.where(table.c.direction == request.direction)
        if request.recognition_basis_code is not None:
            statement = statement.where(
                table.c.recognition_basis_code == request.recognition_basis_code
            )
        if request.occurred_from is not None:
            statement = statement.where(table.c.occurred_on >= request.occurred_from)
        if request.occurred_to is not None:
            statement = statement.where(table.c.occurred_on <= request.occurred_to)
        if after is not None:
            statement = statement.where(
                or_(
                    table.c.occurred_on > after[0],
                    and_(table.c.occurred_on == after[0], table.c.id > after[1]),
                )
            )
        rows = list(
            db.execute(
                statement.order_by(table.c.occurred_on, table.c.id).limit(
                    request.page_size + 1
                )
            ).mappings()
        )
    visible = rows[: request.page_size]
    cursor = None
    if len(rows) > request.page_size:
        cursor = _encode_cursor(context, visible[-1]["occurred_on"], visible[-1]["id"])
    return HistoricalTaxTransactionPageV1(
        tuple(
            HistoricalTaxTransactionV1(
                tenant_id=row["tenant_id"],
                transaction_id=row["id"],
                source_system=row["source_system"],
                source_record_id=row["source_record_id"],
                jurisdiction_id=row["jurisdiction_id"],
                tax_code_id=row["tax_code_id"],
                occurred_on=row["occurred_on"],
                direction=row["direction"],
                recognition_basis_code=row["recognition_basis_code"],
                source_type_label=row["source_type_label"],
                document_kind=row["document_kind"],
                document_ref=row["document_ref"],
                document_line_ref=row["document_line_ref"],
                document_number=row["document_number"],
                journal_ref=row["journal_ref"],
                counterparty_kind=row["counterparty_kind"],
                counterparty_ref=row["counterparty_ref"],
                counterparty_name=row["counterparty_name"],
                counterparty_tax_number_masked=mask_tax_number(
                    row["counterparty_tax_number"]
                ),
                currency_code=row["currency_code"],
                base_amount=row["base_amount"],
                tax_rate=row["tax_rate"],
                tax_amount=row["tax_amount"],
                recoverable_amount=row["recoverable_amount"],
                non_recoverable_amount=row["non_recoverable_amount"],
                exchange_rate=row["exchange_rate"],
                reporting_currency_code=row["reporting_currency_code"],
                reporting_base_amount=row["reporting_base_amount"],
                reporting_tax_amount=row["reporting_tax_amount"],
                source_period_ref=row["source_period_ref"],
                source_return_ref=row["source_return_ref"],
                source_return_box=row["source_return_box"],
                source_marked_reported=row["source_marked_reported"],
                source_recorded_at=row["source_recorded_at"],
                imported_at=row["imported_at"],
            )
            for row in visible
        ),
        cursor,
    )


def summarize_historical_tax(
    db: Session, *, tenant_id: UUID, request: SummarizeHistoricalTaxV1
) -> tuple[HistoricalTaxSummaryRowV1, ...]:
    """Totals by code, direction, basis, month and currency; no names or numbers."""

    _require_tenant(tenant_id)
    table = HistoricalTaxTransaction.__table__
    year = extract("year", table.c.occurred_on)
    month = extract("month", table.c.occurred_on)
    with db.no_autoflush:
        statement = select(
            table.c.tax_code_id,
            table.c.direction,
            table.c.recognition_basis_code,
            year.label("year"),
            month.label("month"),
            table.c.currency_code,
            table.c.reporting_currency_code,
            func.count().label("row_count"),
            func.sum(table.c.base_amount).label("base_amount"),
            func.sum(table.c.tax_amount).label("tax_amount"),
            func.sum(table.c.recoverable_amount).label("recoverable_amount"),
            func.sum(table.c.non_recoverable_amount).label("non_recoverable_amount"),
            func.sum(table.c.reporting_base_amount).label("reporting_base_amount"),
            func.sum(table.c.reporting_tax_amount).label("reporting_tax_amount"),
        ).where(table.c.tenant_id == tenant_id)
        if request.jurisdiction_id is not None:
            statement = statement.where(
                table.c.jurisdiction_id == request.jurisdiction_id
            )
        if request.tax_code_id is not None:
            statement = statement.where(table.c.tax_code_id == request.tax_code_id)
        if request.direction is not None:
            statement = statement.where(table.c.direction == request.direction)
        if request.recognition_basis_code is not None:
            statement = statement.where(
                table.c.recognition_basis_code == request.recognition_basis_code
            )
        if request.occurred_from is not None:
            statement = statement.where(table.c.occurred_on >= request.occurred_from)
        if request.occurred_to is not None:
            statement = statement.where(table.c.occurred_on <= request.occurred_to)
        statement = statement.group_by(
            table.c.tax_code_id,
            table.c.direction,
            table.c.recognition_basis_code,
            year,
            month,
            table.c.currency_code,
            table.c.reporting_currency_code,
        ).order_by(
            table.c.tax_code_id,
            table.c.direction,
            table.c.recognition_basis_code,
            year,
            month,
            table.c.currency_code,
            table.c.reporting_currency_code,
        )
        rows = list(db.execute(statement).mappings())
    return tuple(
        HistoricalTaxSummaryRowV1(
            tax_code_id=row["tax_code_id"],
            direction=row["direction"],
            recognition_basis_code=row["recognition_basis_code"],
            year=int(row["year"]),
            month=int(row["month"]),
            currency_code=row["currency_code"],
            row_count=int(row["row_count"]),
            base_amount=Decimal(row["base_amount"]),
            tax_amount=Decimal(row["tax_amount"]),
            recoverable_amount=Decimal(row["recoverable_amount"]),
            non_recoverable_amount=Decimal(row["non_recoverable_amount"]),
            reporting_currency_code=row["reporting_currency_code"],
            reporting_base_amount=Decimal(row["reporting_base_amount"]),
            reporting_tax_amount=Decimal(row["reporting_tax_amount"]),
        )
        for row in rows
    )


def list_historical_tax_filings(
    db: Session, *, tenant_id: UUID, request: ListHistoricalTaxFilingsV1
) -> HistoricalTaxFilingPageV1:
    """Page filings and period-only rows for one tenant, by period start."""

    _require_tenant(tenant_id)
    table = HistoricalTaxFiling.__table__
    context = _cursor_context("historical-tax-filings-v1", tenant_id, request)
    after = _decode_cursor(request.cursor, context)
    with db.no_autoflush:
        statement = select(table).where(table.c.tenant_id == tenant_id)
        if request.jurisdiction_id is not None:
            statement = statement.where(
                table.c.jurisdiction_id == request.jurisdiction_id
            )
        if request.return_kind_code is not None:
            statement = statement.where(
                table.c.return_kind_code == request.return_kind_code
            )
        if request.state is not None:
            statement = statement.where(table.c.state == request.state)
        if request.period_from is not None:
            statement = statement.where(table.c.period_end >= request.period_from)
        if request.period_to is not None:
            statement = statement.where(table.c.period_start <= request.period_to)
        if after is not None:
            statement = statement.where(
                or_(
                    table.c.period_start > after[0],
                    and_(table.c.period_start == after[0], table.c.id > after[1]),
                )
            )
        rows = list(
            db.execute(
                statement.order_by(table.c.period_start, table.c.id).limit(
                    request.page_size + 1
                )
            ).mappings()
        )
    visible = rows[: request.page_size]
    cursor = None
    if len(rows) > request.page_size:
        cursor = _encode_cursor(context, visible[-1]["period_start"], visible[-1]["id"])
    return HistoricalTaxFilingPageV1(
        tuple(
            HistoricalTaxFilingV1(
                tenant_id=row["tenant_id"],
                filing_id=row["id"],
                source_system=row["source_system"],
                source_record_id=row["source_record_id"],
                source_period_ref=row["source_period_ref"],
                source_return_ref=row["source_return_ref"],
                jurisdiction_id=row["jurisdiction_id"],
                period_label=row["period_label"],
                frequency_code=row["frequency_code"],
                period_start=row["period_start"],
                period_end=row["period_end"],
                due_on=row["due_on"],
                extended_due_on=row["extended_due_on"],
                return_kind_code=row["return_kind_code"],
                state=row["state"],
                source_state_label=row["source_state_label"],
                currency_code=row["currency_code"],
                output_tax=row["output_tax"],
                input_tax=row["input_tax"],
                net_tax=row["net_tax"],
                adjustment=row["adjustment"],
                final_amount=row["final_amount"],
                box_values=row["box_values"],
                filed_on=row["filed_on"],
                filed_by_ref=row["filed_by_ref"],
                filing_reference=row["filing_reference"],
                paid_on=row["paid_on"],
                payment_reference=row["payment_reference"],
                payment_journal_ref=row["payment_journal_ref"],
                amends_filing_id=row["amends_filing_id"],
                amendment_reason=row["amendment_reason"],
                source_recorded_at=row["source_recorded_at"],
                imported_at=row["imported_at"],
            )
            for row in visible
        ),
        cursor,
    )


def read_historical_counterparty_tax_number(
    db: Session, *, tenant_id: UUID, transaction_id: UUID
) -> str | None:
    """Return ONE full tax number, or None when the row has none.

    The caller must have checked the permission to see it and must audit the
    read; this function does neither. The error never carries the value.
    """

    _require_tenant(tenant_id)
    if not isinstance(transaction_id, UUID):
        raise TaxRuleViolation("transaction_id must be a UUID")
    table = HistoricalTaxTransaction.__table__
    with db.no_autoflush:
        row = db.execute(
            select(table.c.counterparty_tax_number).where(
                table.c.tenant_id == tenant_id, table.c.id == transaction_id
            )
        ).first()
    if row is None:
        raise TaxNotFound("historical tax row not found")
    value = row[0]
    return value if isinstance(value, str) else None


__all__ = [
    "HISTORICAL_DIRECTIONS",
    "HISTORICAL_FILING_STATES",
    "HistoricalTaxFilingPageV1",
    "HistoricalTaxFilingV1",
    "HistoricalTaxSummaryRowV1",
    "HistoricalTaxTransactionPageV1",
    "HistoricalTaxTransactionV1",
    "ListHistoricalTaxFilingsV1",
    "ListHistoricalTaxTransactionsV1",
    "SummarizeHistoricalTaxV1",
    "list_historical_tax_filings",
    "list_historical_tax_transactions",
    "mask_tax_number",
    "read_historical_counterparty_tax_number",
    "summarize_historical_tax",
]
