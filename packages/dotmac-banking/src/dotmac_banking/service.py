"""Flush-only owner for banking masters, observations, matching and reconciliation."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

from dotmac_kernel.money import Currency
from dotmac_kernel.record_secrets import put_secret
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_banking import accounts as _account_rules  # noqa: F401
from dotmac_banking import cash_accounts
from dotmac_banking.contracts import (
    BankAccountInput,
    BankInstitutionInput,
    MatchPolicyInput,
    MatchSuggestion,
)
from dotmac_banking.models import (
    AccountHolds,
    BankAccount,
    BankInstitution,
    BankStatement,
    BankStatementLine,
    BankTransfer,
    CashAccountObservation,
    MatchPolicy,
)


class BankingNotFound(LookupError):
    """A tenant-local banking record does not exist."""


class BankingConflict(ValueError):
    """A banking identity or immutable observation conflicts with existing data."""


class MatchRuleViolation(ValueError):
    """A statement, match or reconciliation violates its configured policy."""


def _clean(value: str, label: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise MatchRuleViolation(f"{label} must not be blank")
    return cleaned


def _institution(db: Session, tenant_id: UUID, institution_id: UUID) -> BankInstitution:
    row = db.scalar(
        select(BankInstitution).where(
            BankInstitution.tenant_id == tenant_id,
            BankInstitution.id == institution_id,
        )
    )
    if row is None:
        raise BankingNotFound("bank institution not found")
    return row


def _account(
    db: Session, tenant_id: UUID, account_id: UUID, *, lock: bool = False
) -> BankAccount:
    statement = select(BankAccount).where(
        BankAccount.tenant_id == tenant_id, BankAccount.id == account_id
    )
    if lock:
        statement = statement.with_for_update()
    row = db.scalar(statement)
    if row is None:
        raise BankingNotFound("bank account not found")
    return row


def _quantum(minor_units: int) -> Decimal:
    return Decimal(1).scaleb(-minor_units)


def create_bank_institution(
    db: Session, *, tenant_id: UUID, command: BankInstitutionInput
) -> BankInstitution:
    code = _clean(command.code, "institution code")
    existing = db.scalar(
        select(BankInstitution).where(
            BankInstitution.tenant_id == tenant_id, BankInstitution.code == code
        )
    )
    if existing is not None:
        raise BankingConflict(f"bank institution {code} already exists")
    country = command.country_code.strip().upper()
    if len(country) != 2 or not country.isalpha() or not country.isascii():
        raise MatchRuleViolation("country code must be a two-letter code")
    row = BankInstitution(
        tenant_id=tenant_id,
        code=code,
        name=_clean(command.name, "institution name"),
        country_code=country,
        clearing_code=(
            command.clearing_code.strip() if command.clearing_code else None
        ),
        status="active",
    )
    db.add(row)
    db.flush()
    return row


def update_bank_institution(
    db: Session,
    *,
    tenant_id: UUID,
    institution_id: UUID,
    name: str,
    clearing_code: str | None,
) -> BankInstitution:
    row = _institution(db, tenant_id, institution_id)
    if row.status != "active":
        raise BankingConflict("retired bank institution cannot be changed")
    row.name = _clean(name, "institution name")
    row.clearing_code = clearing_code.strip() if clearing_code else None
    db.flush()
    return row


def create_bank_account(
    db: Session, *, tenant_id: UUID, command: BankAccountInput
) -> BankAccount:
    return add_bank_account(
        db,
        tenant_id=tenant_id,
        institution_id=command.institution_id,
        account_code=command.account_code,
        account_name=command.account_name,
        account_type_code=command.account_type_code,
        currency=command.currency,
        cash_account_ref=command.cash_account_ref,
        number=_clean(command.account_identifier, "account identifier"),
    )


def add_bank_account(
    db: Session,
    *,
    tenant_id: UUID,
    institution_id: UUID,
    account_code: str,
    account_name: str,
    account_type_code: str,
    currency: Currency,
    cash_account_ref: str | None,
    number: str | None,
    holds: str = AccountHolds.OUR_MONEY,
) -> BankAccount:
    """The one road of a new account; its number may be set later."""
    holds = AccountHolds(holds)
    named = (cash_account_ref or "").strip()
    if named and (why := cash_accounts.why_refused(db, tenant_id, named, holds)):
        raise BankingConflict(why)
    institution = _institution(db, tenant_id, institution_id)
    if institution.status != "active":
        raise BankingConflict("bank institution is retired")
    code = _clean(account_code, "account code")
    if db.scalar(
        select(BankAccount.id).where(
            BankAccount.tenant_id == tenant_id, BankAccount.account_code == code
        )
    ):
        raise BankingConflict("bank account code already exists")
    row = BankAccount(
        id=uuid4(),
        tenant_id=tenant_id,
        institution_id=institution_id,
        account_code=code,
        account_name=_clean(account_name, "account name"),
        account_type_code=_clean(account_type_code, "account type code"),
        currency_code=currency.code,
        minor_units=currency.minor_units,
        cash_account_ref=(cash_account_ref or "").strip() or None,
        holds=holds,
        number_changed_at=None if number is None else datetime.now(UTC),
        status="active",
    )
    if number is not None:
        put_secret(row, "number_secret_sealed", number)
    db.add(row)
    db.flush()
    return row


def update_bank_account(
    db: Session,
    *,
    tenant_id: UUID,
    account_id: UUID,
    account_name: str,
    cash_account_ref: str | None,
) -> BankAccount:
    row = _account(db, tenant_id, account_id, lock=True)
    if row.status == "closed":
        raise BankingConflict("closed bank account cannot be changed")
    row.account_name = _clean(account_name, "account name")
    ledger_account = (cash_account_ref or "").strip() or None
    # What was booked stays where it was booked: the account is named once.
    if row.cash_account_ref and ledger_account != row.cash_account_ref:
        transfer = db.scalar(
            select(BankTransfer.id)
            .where(
                BankTransfer.tenant_id == tenant_id,
                (BankTransfer.from_account_id == row.id)
                | (BankTransfer.to_account_id == row.id),
            )
            .limit(1)
        )
        if transfer is not None:
            raise BankingConflict("the ledger account is fixed after a transfer")
    # one already named is left as it is: the check lists it
    if (
        ledger_account
        and ledger_account != row.cash_account_ref
        and (why := cash_accounts.why_refused(db, tenant_id, ledger_account, row.holds))
    ):
        raise BankingConflict(why)
    row.cash_account_ref = ledger_account
    db.flush()
    return row


def list_bank_accounts(db: Session, *, tenant_id: UUID) -> tuple[BankAccount, ...]:
    return tuple(
        db.scalars(
            select(BankAccount)
            .where(BankAccount.tenant_id == tenant_id)
            .order_by(BankAccount.account_code)
        ).all()
    )


def create_match_policy(
    db: Session, *, tenant_id: UUID, command: MatchPolicyInput
) -> MatchPolicy:
    if command.amount_tolerance < 0 or command.date_window_days < 0:
        raise MatchRuleViolation("match tolerance and date window must be non-negative")
    if command.reference_match_mode not in {"none", "contains", "exact"}:
        raise MatchRuleViolation("unknown reference match mode")
    if command.amount_weight + command.date_weight + command.reference_weight != 100:
        raise MatchRuleViolation("match-policy weights must total 100")
    if min(command.amount_weight, command.date_weight, command.reference_weight) < 0:
        raise MatchRuleViolation("match-policy weights must be non-negative")
    if not 0 <= command.minimum_confidence <= 100:
        raise MatchRuleViolation("minimum confidence must be between 0 and 100")
    row = MatchPolicy(
        tenant_id=tenant_id,
        code=_clean(command.code, "match policy code"),
        name=_clean(command.name, "match policy name"),
        amount_tolerance=command.amount_tolerance,
        date_window_days=command.date_window_days,
        reference_match_mode=command.reference_match_mode,
        amount_weight=command.amount_weight,
        date_weight=command.date_weight,
        reference_weight=command.reference_weight,
        minimum_confidence=command.minimum_confidence,
        direction=command.direction.value if command.direction else None,
        is_active=True,
    )
    db.add(row)
    db.flush()
    return row


def _line_and_statement(
    db: Session, tenant_id: UUID, line_id: UUID, *, lock: bool = False
) -> tuple[BankStatementLine, BankStatement]:
    statement = select(BankStatementLine).where(
        BankStatementLine.tenant_id == tenant_id, BankStatementLine.id == line_id
    )
    if lock:
        statement = statement.with_for_update()
    line = db.scalar(statement)
    if line is None:
        raise BankingNotFound("bank statement line not found")
    header = db.scalar(
        select(BankStatement).where(
            BankStatement.tenant_id == tenant_id,
            BankStatement.id == line.statement_id,
        )
    )
    if header is None:
        raise BankingNotFound("bank statement not found")
    return line, header


def _reference_matches(mode: str, left: str | None, right: str | None) -> bool:
    if mode == "none":
        return True
    left_clean = (left or "").strip().casefold()
    right_clean = (right or "").strip().casefold()
    if not left_clean or not right_clean:
        return False
    if mode == "exact":
        return left_clean == right_clean
    return left_clean in right_clean or right_clean in left_clean


def suggest_matches(
    db: Session,
    *,
    tenant_id: UUID,
    statement_line_id: UUID,
    policy_id: UUID,
) -> tuple[MatchSuggestion, ...]:
    line, header = _line_and_statement(db, tenant_id, statement_line_id)
    policy = db.scalar(
        select(MatchPolicy).where(
            MatchPolicy.tenant_id == tenant_id,
            MatchPolicy.id == policy_id,
            MatchPolicy.is_active.is_(True),
        )
    )
    if policy is None:
        raise BankingNotFound("active match policy not found")
    if policy.direction is not None and policy.direction != line.direction:
        return ()
    candidates = list(
        db.scalars(
            select(CashAccountObservation).where(
                CashAccountObservation.tenant_id == tenant_id,
                CashAccountObservation.account_id == header.account_id,
                CashAccountObservation.direction == line.direction,
                CashAccountObservation.status == "standing",
                CashAccountObservation.effective_on
                >= line.transaction_date - timedelta(days=policy.date_window_days),
                CashAccountObservation.effective_on
                <= line.transaction_date + timedelta(days=policy.date_window_days),
            )
        ).all()
    )
    reference_candidates = [
        item
        for item in candidates
        if _reference_matches(
            policy.reference_match_mode, line.reference, item.reference
        )
    ]
    # Two transfers of one amount on one day are different money: a transfer is
    # suggested only where the bank line says its reference.
    said = f"{line.reference or ''} {line.description}".casefold()
    reference_candidates = [
        item
        for item in reference_candidates
        if not item.source_ref.startswith("banking.transfer:")
        or (item.reference or "").casefold() in said
    ]
    group_total = sum((item.amount for item in reference_candidates), Decimal(0))
    group_matches = abs(group_total - line.amount) <= policy.amount_tolerance
    suggestions: list[MatchSuggestion] = []
    for item in reference_candidates:
        difference = abs(item.amount - line.amount)
        if group_matches:
            amount_score = policy.amount_weight
        elif difference <= policy.amount_tolerance:
            amount_score = policy.amount_weight
        else:
            amount_score = 0
        days = abs((item.effective_on - line.transaction_date).days)
        if policy.date_window_days == 0:
            date_score = policy.date_weight if days == 0 else 0
        else:
            date_score = round(
                policy.date_weight
                * (policy.date_window_days - days)
                / policy.date_window_days
            )
        reference_score = (
            policy.reference_weight
            if _reference_matches(
                policy.reference_match_mode, line.reference, item.reference
            )
            else 0
        )
        confidence = amount_score + date_score + reference_score
        if confidence >= policy.minimum_confidence:
            suggestions.append(
                MatchSuggestion(
                    observation_id=item.id,
                    confidence=confidence,
                    amount_score=amount_score,
                    date_score=date_score,
                    reference_score=reference_score,
                )
            )
    return tuple(
        sorted(
            suggestions, key=lambda item: (-item.confidence, str(item.observation_id))
        )
    )


__all__ = [
    "BankingConflict",
    "BankingNotFound",
    "MatchRuleViolation",
    "create_bank_account",
    "create_bank_institution",
    "create_match_policy",
    "list_bank_accounts",
    "suggest_matches",
    "update_bank_account",
    "update_bank_institution",
]
