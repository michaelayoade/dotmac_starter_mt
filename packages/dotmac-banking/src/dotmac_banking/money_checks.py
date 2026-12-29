"""Money at the bank that nobody has placed (one list with the exceptions page).

No amounts: a line may be a salary, and those are payroll's to see.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Final
from uuid import UUID

from dotmac_kernel.display import company_day
from dotmac_kernel.money_checks import MoneyCheck, MoneyRow, register_money_checks
from dotmac_kernel.setting_domains import SettingDomain
from dotmac_kernel.setting_scopes import SettingScope
from dotmac_kernel.settings_models import SettingValueType
from dotmac_kernel.settings_resolver import (
    SettingSpec,
    register_specs,
    resolve_strict,
)
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from dotmac_banking import cash_accounts, ledger_compare
from dotmac_banking.models import (
    SCHEMA,
    BankStatementLine,
    CashAccountObservation,
    MatchAllocation,
    MatchDecision,
)

UNPLACED_AFTER_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("banking"),
    key="unplaced_after_days",
    value_type=SettingValueType.integer,
    default=3,
    label="Days before a bank line counts as not placed",
)
SUSPICIOUS_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("banking"),
    key="suspicious_match_days",
    value_type=SettingValueType.integer,
    default=60,
    min_value=0,
    max_value=730,
    label="Days a doubtful-looking match stays listed",
    description="0: none are listed.",
)
register_specs([UNPLACED_AFTER_DAYS, SUSPICIOUS_DAYS])


def suspicious_matches(db: Session, tenant_id: UUID) -> tuple[MoneyRow, ...]:
    """Standing matches made to money noted elsewhere where the two say
    different references. A booking from the line itself is left out."""
    days = int(
        resolve_strict(db, SUSPICIOUS_DAYS, scope=SettingScope.tenant(tenant_id))
    )
    if not days:
        return ()
    rows = db.execute(
        select(
            MatchDecision.id,
            MatchDecision.decided_at,
            BankStatementLine.reference,
            BankStatementLine.description,
            CashAccountObservation.reference.label("noted"),
        )
        .join(
            BankStatementLine,
            BankStatementLine.id == MatchDecision.statement_line_id,
        )
        .join(MatchAllocation, MatchAllocation.decision_id == MatchDecision.id)
        .join(
            CashAccountObservation,
            CashAccountObservation.id == MatchAllocation.observation_id,
        )
        .where(
            MatchDecision.tenant_id == tenant_id,
            MatchDecision.status == "accepted",
            MatchDecision.decided_at >= datetime.now(UTC) - timedelta(days=days),
        )
        .order_by(MatchDecision.decided_at)
    )
    found: dict[UUID, MoneyRow] = {}
    for row in rows:
        noted = (row.noted or "").strip().casefold()
        line = f"{row.reference or ''} {row.description}".casefold()
        if noted and (row.reference or "").strip() and noted not in line:
            found[row.id] = MoneyRow(
                str(row.id), company_day(db, tenant_id, row.decided_at), None
            )
    return tuple(found.values())


@dataclass(frozen=True, slots=True)
class _Aged(MoneyCheck):
    """Its query takes ``:latest``, the day the setting allows until."""

    def find(self, db: Session, tenant_id: UUID) -> tuple[MoneyRow, ...]:
        days = resolve_strict(
            db, UNPLACED_AFTER_DAYS, scope=SettingScope.tenant(tenant_id)
        )
        latest = company_day(db, tenant_id, datetime.now(UTC)) - timedelta(
            days=int(days)
        )
        rows = db.execute(text(self.sql), {"tenant_id": tenant_id, "latest": latest})
        return tuple(MoneyRow(str(r.record), r.since, r.amount) for r in rows)


#: What the comparison with the ledger reads here.
_COMPARED = tuple(
    f"{SCHEMA}.{name}"
    for name in (
        "bank_accounts",
        "bank_statements",
        "bank_statement_lines",
        "cash_account_observations",
        "match_allocations",
        "match_decisions",
    )
)

register_money_checks(
    MoneyCheck(
        "bank.ledger_account_not_cash",
        0,
        "banking",
        "banking.account.change_ledger",
        "Mark the ledger account as cash, or name one that is; for a card "
        "account, name a liability that isn't cash.",
        rows=cash_accounts.check_rows,
        tables=(f"{SCHEMA}.bank_accounts",),
        kind="banking.bank_account",
    ),
    MoneyCheck(
        "bank.ledger_differs",
        0,
        "banking",
        "banking.reconciliation.prepare",
        "Look at the account's page: it names each cause.",
        rows=ledger_compare.differing_rows,
        tables=_COMPARED,
        kind="banking.bank_account",
    ),
    MoneyCheck(
        "bank.ledger_not_compared",
        0,
        "banking",
        "banking.reconciliation.prepare",
        "Name the ledger account, or import a statement with its closing balance.",
        rows=ledger_compare.uncompared_rows,
        tables=_COMPARED,
        kind="banking.bank_account",
        informs=True,
    ),
    _Aged(
        "bank.statement_line_unplaced",
        0,
        "banking",
        "banking.reconciliation.prepare",
        "Match the line.",
        f"""
        SELECT statement_id AS record, min(transaction_date) AS since,
               NULL AS amount
        FROM {SCHEMA}.bank_statement_lines
        WHERE tenant_id = :tenant_id AND NOT is_matched
          AND transaction_date <= :latest
        GROUP BY statement_id
        """,  # noqa: S608 - own schema and literals; values are bound
        kind="banking.bank_statement",
    ),
    MoneyCheck(
        "bank.match_suspicious",
        0,
        "banking",
        "banking.statement.match",
        "Look at the match; take it back if it is wrong.",
        rows=suspicious_matches,
        tables=tuple(
            f"{SCHEMA}.{name}"
            for name in (
                "match_decisions",
                "match_allocations",
                "bank_statement_lines",
                "cash_account_observations",
            )
        ),
        kind="banking.bank_match",
    ),
    MoneyCheck(
        "bank.file_line_unknown",
        0,
        "banking",
        "banking.bank_file.confirm",
        "Mark the line paid or not paid.",
        f"""
        SELECT f.id AS record, min(f.made_at) AS since, NULL AS amount
        FROM {SCHEMA}.bank_file_lines l
        JOIN {SCHEMA}.bank_files f
          ON f.tenant_id = l.tenant_id AND f.id = l.file_id
        WHERE l.tenant_id = :tenant_id AND l.status = 'unknown'
        GROUP BY f.id
        """,  # noqa: S608 - own schema and literals; values are bound
        kind="banking.bank_file",
    ),
)
