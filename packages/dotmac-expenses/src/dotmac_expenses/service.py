"""One transaction-participating service owner for Expenses decisions."""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID

from dotmac_files import (
    FileAlreadyLinked,
    InvalidFileState,
    LinkedFile,
    NotTheUploader,
    StoredFileNotFound,
    UploaderUnknown,
    attach_file,
    records_with_content,
    release_file_link,
    require_uploader,
)
from dotmac_kernel import other_work
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.models import Party, PartyRoleGrant, Role
from dotmac_kernel.money import DEFAULT_ROUNDING
from dotmac_kernel.person_now import holders, person_now
from dotmac_kernel.web_surfaces import STAFF
from dotmac_numbering import (
    DeclaredSeries,
    SeriesConfiguration,
    allocate,
    declare_series,
    ensure_series,
)
from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from dotmac_expenses import claim_ground, claim_sending, steps
from dotmac_expenses.claim_records import ClaimReceived, ReceivedState
from dotmac_expenses.contracts import (
    AddPolicyRule,
    ApplyDecision,
    ApprovedLineAmount,
    AttachReceipt,
    AttachStoredReceipt,
    Beyond,
    ClaimLiabilityStatus,
    ClaimLineDraft,
    ClaimStatus,
    Conflict,
    CreateCategory,
    CreateClaim,
    CreatePolicyRevision,
    Decision,
    EvaluationFinding,
    EvaluationResult,
    InvalidCommand,
    InvalidLifecycle,
    LimitAction,
    LimitPeriod,
    NotFound,
    NotPermitted,
    PolicyContext,
    PolicyStatus,
    PolicyTarget,
    ReceiptVerificationStatus,
    RefusalCode,
    ReimbursementEligibility,
    ReviseClaim,
    SubmissionOutcome,
    refuse,
)
from dotmac_expenses.costs import PROJECT, VEHICLE, VISIT, named
from dotmac_expenses.models import (
    ClaimLiability,
    CompanyCard,
    ExpenseCategory,
    ExpenseClaim,
    ExpenseClaimLine,
    ExpenseLifecycleEvent,
    ExpensePolicy,
    ExpensePolicyEvaluation,
    ExpensePolicyRule,
    ExpenseReceipt,
    PaidBy,
)
from dotmac_expenses.proof import is_proven

_MONEY_QUANTUM = Decimal("0.01")
_CODE_RE = re.compile(r"[^A-Z0-9]+")
_SHA256_RE = re.compile(r"[0-9a-f]{64}")
#: Where receipts recorded earlier are held: only ever let go of.
_RECEIPT_RECORD = "expenses.receipt"
#: What a line's files hang on: its page's code, not the kind's second name.
_LINE_RECORD = "expenses.claim_line"
CLAIM_SERIES_CODE = "expense.claim"
#: The declared default: numbering creates it only if the organisation has no
#: series under this code.
CLAIM_SERIES = SeriesConfiguration(
    series_code=CLAIM_SERIES_CODE,
    prefix="EXP",
    include_year=True,
    reset_policy="yearly",
)
declare_series(
    lambda db, scope: (
        [DeclaredSeries("Expense claims", default=CLAIM_SERIES)]
        if isinstance(scope, TenantScope)
        else []
    )
)


@dataclass(frozen=True, slots=True)
class _EvaluationLine:
    id: UUID
    category_id: UUID
    amount: Decimal
    occurred_on: date
    has_usable_receipt: bool


SUBMIT_PERMISSION = "expenses.claims.submit"
APPROVE_PERMISSION = "expenses.claims.approve"
CANCEL_PERMISSION = "expenses.claims.cancel"
SETTINGS_PERMISSION = "expenses.settings.manage"
CLAIMS_READ = "expenses.claims.read"


def _conflict_scope(db: Session) -> AbstractContextManager[None]:
    """Load the database boundary lazily so package imports need no DB config."""

    from dotmac_kernel.db import conflict_savepoint

    return conflict_savepoint(db)


def _money(value: Decimal, *, field: str, allow_zero: bool = False) -> Decimal:
    try:
        amount = Decimal(value).quantize(_MONEY_QUANTUM, rounding=DEFAULT_ROUNDING)
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise InvalidCommand(f"{field} must be a finite decimal amount") from exc
    if not amount.is_finite() or amount < 0 or (amount == 0 and not allow_zero):
        qualifier = "non-negative" if allow_zero else "greater than zero"
        raise InvalidCommand(f"{field} must be {qualifier}")
    return amount


def _tax(value: Decimal, amount: Decimal) -> Decimal:
    tax = _money(value, field="tax_amount", allow_zero=True)
    if tax >= amount:
        raise InvalidCommand("VAT is part of the amount, so it is less than it")
    return tax


def _optional_money(
    value: Decimal | None, *, field: str, allow_zero: bool = False
) -> Decimal | None:
    if value is None:
        return None
    return _money(value, field=field, allow_zero=allow_zero)


def _code(value: str, *, field: str) -> str:
    normalized = _CODE_RE.sub("-", value.strip().upper()).strip("-")
    if not normalized:
        raise InvalidCommand(f"{field} is required")
    if len(normalized) > 80:
        raise InvalidCommand(f"{field} is too long")
    return normalized


def _text(value: str, *, field: str, maximum: int) -> str:
    normalized = value.strip()
    if not normalized:
        raise InvalidCommand(f"{field} is required")
    if len(normalized) > maximum:
        raise InvalidCommand(f"{field} is too long")
    return normalized


def _optional_text(value: str | None, *, maximum: int) -> str | None:
    if value is None:
        return None
    normalized = value.strip()
    if not normalized:
        return None
    if len(normalized) > maximum:
        raise InvalidCommand("text value is too long")
    return normalized


def _currency(value: str) -> str:
    normalized = value.strip().upper()
    if len(normalized) != 3 or not normalized.isascii() or not normalized.isalpha():
        raise InvalidCommand("currency_code must be a three-letter ASCII code")
    return normalized


def _applicability_key(value: str | None) -> str | None:
    if value is None:
        return None
    normalized = value.strip().lower()
    if not normalized:
        return None
    if len(normalized) > 80:
        raise InvalidCommand("applicability_key is too long")
    return normalized


def _party_exists(db: Session, *, tenant_id: UUID, party_id: UUID) -> bool:
    return (
        db.scalar(
            select(Party.id).where(
                Party.tenant_id == tenant_id,
                Party.id == party_id,
            )
        )
        is not None
    )


def _category(
    db: Session, *, tenant_id: UUID, category_id: UUID, active: bool = False
) -> ExpenseCategory:
    query = select(ExpenseCategory).where(
        ExpenseCategory.tenant_id == tenant_id,
        ExpenseCategory.id == category_id,
    )
    if active:
        query = query.where(ExpenseCategory.is_active.is_(True))
    row = db.scalar(query)
    if row is None:
        raise NotFound(f"expense category {category_id} was not found")
    return row


def create_category(
    db: Session, *, scope: TenantScope, command: CreateCategory
) -> ExpenseCategory:
    code = _code(command.code, field="category code")
    if db.scalar(
        select(ExpenseCategory.id).where(
            ExpenseCategory.tenant_id == scope.tenant_id,
            ExpenseCategory.code == code,
        )
    ):
        raise Conflict(f"expense category code {code!r} already exists")
    receipt_threshold = _optional_money(
        command.receipt_threshold,
        field="receipt_threshold",
        allow_zero=True,
    )
    max_line = _optional_money(command.max_amount_per_line, field="max_amount_per_line")
    max_claim = _optional_money(
        command.max_amount_per_claim, field="max_amount_per_claim"
    )
    row = ExpenseCategory(
        tenant_id=scope.tenant_id,
        code=code,
        name=_text(command.name, field="category name", maximum=160),
        description=_optional_text(command.description, maximum=4000),
        requires_receipt=command.requires_receipt,
        receipt_threshold=receipt_threshold,
        max_amount_per_line=max_line,
        max_amount_per_claim=max_claim,
        is_active=command.is_active,
        over_limit=Beyond(command.over_limit).value,
        missing_receipt=Beyond(command.missing_receipt).value,
        tax_code=command.tax_code,
    )
    try:
        with _conflict_scope(db):
            db.add(row)
            db.flush()
    except IntegrityError as exc:
        raise Conflict(f"expense category code {code!r} already exists") from exc
    return row


def create_policy_revision(
    db: Session, *, scope: TenantScope, command: CreatePolicyRevision
) -> ExpensePolicy:
    code = _code(command.code, field="policy code")
    if command.version <= 0:
        raise InvalidCommand("policy version must be positive")
    if (
        command.effective_to is not None
        and command.effective_to < command.effective_from
    ):
        raise InvalidCommand("effective_to cannot be before effective_from")
    row = ExpensePolicy(
        tenant_id=scope.tenant_id,
        code=code,
        name=_text(command.name, field="policy name", maximum=200),
        version=command.version,
        currency_code=_currency(command.currency_code),
        effective_from=command.effective_from,
        effective_to=command.effective_to,
        description=_optional_text(command.description, maximum=4000),
        status=PolicyStatus.DRAFT,
    )
    try:
        with _conflict_scope(db):
            db.add(row)
            db.flush()
    except IntegrityError as exc:
        raise Conflict(
            f"policy {code!r} version {command.version} already exists"
        ) from exc
    return row


def _policy(
    db: Session, *, tenant_id: UUID, policy_id: UUID, lock: bool = False
) -> ExpensePolicy:
    query = (
        select(ExpensePolicy)
        .where(
            ExpensePolicy.tenant_id == tenant_id,
            ExpensePolicy.id == policy_id,
        )
        .options(selectinload(ExpensePolicy.rules))
    )
    if lock:
        query = query.with_for_update()
    row = db.scalar(query)
    if row is None:
        raise NotFound(f"expense policy {policy_id} was not found")
    return row


def add_policy_rule(
    db: Session, *, scope: TenantScope, command: AddPolicyRule
) -> ExpensePolicyRule:
    policy = _policy(
        db, tenant_id=scope.tenant_id, policy_id=command.policy_id, lock=True
    )
    if policy.status != PolicyStatus.DRAFT:
        raise InvalidLifecycle("a published or retired policy revision is immutable")
    category_id = command.category_id
    if category_id is not None:
        _category(db, tenant_id=scope.tenant_id, category_id=category_id)
    code = _code(command.code, field="rule code")
    if command.priority < 0:
        raise InvalidCommand("priority must be non-negative")
    row = ExpensePolicyRule(
        tenant_id=scope.tenant_id,
        policy_id=policy.id,
        category_id=category_id,
        code=code,
        name=_text(command.name, field="rule name", maximum=200),
        description=_optional_text(command.description, maximum=4000),
        target=command.target,
        period=command.period,
        action=command.action,
        limit_amount=_money(command.limit_amount, field="limit_amount"),
        applicability_key=_applicability_key(command.applicability_key),
        priority=command.priority,
    )
    try:
        with _conflict_scope(db):
            db.add(row)
            db.flush()
    except IntegrityError as exc:
        raise Conflict(f"policy rule code {code!r} already exists") from exc
    return row


def publish_policy(
    db: Session,
    *,
    scope: TenantScope,
    policy_id: UUID,
    published_at: datetime,
) -> ExpensePolicy:
    policy = _policy(db, tenant_id=scope.tenant_id, policy_id=policy_id, lock=True)
    if policy.status == PolicyStatus.PUBLISHED:
        return policy
    if policy.status != PolicyStatus.DRAFT:
        raise InvalidLifecycle("only a draft policy revision can be published")
    rule_count = db.scalar(
        select(func.count())
        .select_from(ExpensePolicyRule)
        .where(
            ExpensePolicyRule.tenant_id == scope.tenant_id,
            ExpensePolicyRule.policy_id == policy.id,
        )
    )
    if not rule_count:
        raise InvalidLifecycle("a policy needs at least one rule before publication")
    end = policy.effective_to or date.max
    overlap = db.scalar(
        select(ExpensePolicy.id).where(
            ExpensePolicy.tenant_id == scope.tenant_id,
            ExpensePolicy.id != policy.id,
            ExpensePolicy.code == policy.code,
            ExpensePolicy.currency_code == policy.currency_code,
            ExpensePolicy.status == PolicyStatus.PUBLISHED,
            ExpensePolicy.effective_from <= end,
            or_(
                ExpensePolicy.effective_to.is_(None),
                ExpensePolicy.effective_to >= policy.effective_from,
            ),
        )
    )
    if overlap is not None:
        raise Conflict(
            f"published policy {policy.code!r} has an overlapping effective revision"
        )
    steps.run(
        db,
        scope.tenant_id,
        [
            steps.Step(
                policy,
                PolicyStatus.PUBLISHED,
                "policy_published",
                SETTINGS_PERMISSION,
                {"published_at": published_at},
            )
        ],
    )
    return policy


def retire_policy(
    db: Session,
    *,
    scope: TenantScope,
    policy_id: UUID,
    retired_at: datetime,
) -> ExpensePolicy:
    policy = _policy(db, tenant_id=scope.tenant_id, policy_id=policy_id, lock=True)
    if policy.status == PolicyStatus.RETIRED:
        return policy
    if policy.status != PolicyStatus.PUBLISHED:
        raise InvalidLifecycle("only a published policy revision can be retired")
    steps.run(
        db,
        scope.tenant_id,
        [
            steps.Step(
                policy,
                PolicyStatus.RETIRED,
                "policy_retired",
                SETTINGS_PERMISSION,
                {"retired_at": retired_at},
            )
        ],
    )
    return policy


def _event(
    db: Session,
    *,
    tenant_id: UUID,
    claim_id: UUID,
    from_status: str | None,
    to_status: str,
    actor_reference: str,
    occurred_at: datetime,
    decision_reference: str | None = None,
    reason: str | None = None,
) -> ExpenseLifecycleEvent:
    row = ExpenseLifecycleEvent(
        tenant_id=tenant_id,
        claim_id=claim_id,
        from_status=from_status,
        to_status=to_status,
        actor_reference=_text(actor_reference, field="actor_reference", maximum=255),
        decision_reference=_optional_text(decision_reference, maximum=255),
        reason=_optional_text(reason, maximum=4000),
        occurred_at=occurred_at,
    )
    db.add(row)
    return row


def _next_number(
    db: Session,
    *,
    scope: TenantScope,
    series: SeriesConfiguration,
    record_id: UUID,
    on: date,
) -> str:
    """The next number from the organisation's series for that kind of record."""
    ensure_series(db, scope=scope, configuration=series)
    return allocate(
        db,
        scope=scope,
        series_code=series.series_code,
        reference_date=on,
        idempotency_key=f"{series.series_code}:{record_id}",
    ).formatted_number


def create_claim(
    db: Session,
    *,
    scope: TenantScope,
    command: CreateClaim,
    actor_reference: str,
    recorded_at: datetime,
) -> ExpenseClaim:
    if not _party_exists(
        db, tenant_id=scope.tenant_id, party_id=command.claimant_party_id
    ):
        raise NotFound(f"claimant party {command.claimant_party_id} was not found")
    if (
        command.expense_period_start is not None
        and command.expense_period_end is not None
        and command.expense_period_end < command.expense_period_start
    ):
        raise InvalidCommand("expense period end cannot be before its start")
    claim_id = command.claim_id or uuid.uuid4()
    reference = (
        _next_number(
            db,
            scope=scope,
            series=CLAIM_SERIES,
            record_id=claim_id,
            on=command.claim_date,
        )
        if command.reference is None
        else _text(command.reference, field="claim reference", maximum=80)
    )
    lines: list[tuple[Any, ...]] = []
    for draft in command.lines:
        category = _category(
            db,
            tenant_id=scope.tenant_id,
            category_id=draft.category_id,
            active=True,
        )
        lines.append(
            (
                category.id,
                _text(draft.description, field="line description", maximum=500),
                _money(draft.claimed_amount, field="claimed_amount"),
                draft.expense_date,
                _optional_text(draft.vendor_name, maximum=200),
                _optional_text(draft.notes, maximum=4000),
                _tax(draft.tax_amount, draft.claimed_amount),
                named(
                    db,
                    scope.tenant_id,
                    VISIT,
                    draft.visit_id,
                    actor=actor_reference,
                ),
                named(
                    db,
                    scope.tenant_id,
                    PROJECT,
                    draft.project_id,
                    actor=actor_reference,
                ),
                named(
                    db,
                    scope.tenant_id,
                    VEHICLE,
                    draft.vehicle_id,
                    actor=actor_reference,
                ),
                _job(db, scope.tenant_id, actor_reference, draft.other_work),
            )
        )
    row = ExpenseClaim(
        id=claim_id,
        tenant_id=scope.tenant_id,
        reference=reference,
        claimant_party_id=command.claimant_party_id,
        purpose=_text(command.purpose, field="claim purpose", maximum=500),
        claim_date=command.claim_date,
        expense_period_start=command.expense_period_start,
        expense_period_end=command.expense_period_end,
        currency_code=_currency(command.currency_code),
        notes=_optional_text(command.notes, maximum=4000),
        total_claimed_amount=sum((item[2] for item in lines), Decimal("0")),
        status=ClaimStatus.DRAFT,
    )
    try:
        with _conflict_scope(db):
            db.add(row)
            db.flush()
            for sequence, line in enumerate(lines):
                db.add(
                    ExpenseClaimLine(
                        tenant_id=scope.tenant_id,
                        claim_id=row.id,
                        category_id=line[0],
                        sequence=sequence,
                        description=line[1],
                        claimed_amount=line[2],
                        expense_date=line[3],
                        vendor_name=line[4],
                        notes=line[5],
                        tax_amount=line[6],
                        visit_id=line[7],
                        project_id=line[8],
                        vehicle_id=line[9],
                        **line[10],
                    )
                )
            _event(
                db,
                tenant_id=scope.tenant_id,
                claim_id=row.id,
                from_status=None,
                to_status=ClaimStatus.DRAFT.value,
                actor_reference=actor_reference,
                occurred_at=recorded_at,
            )
            db.flush()
    except IntegrityError as exc:
        raise Conflict(f"expense claim reference {reference!r} already exists") from exc
    db.refresh(row, attribute_names=["lines"])
    return row


def _claim(
    db: Session, *, tenant_id: UUID, claim_id: UUID, lock: bool = False
) -> ExpenseClaim:
    query = (
        select(ExpenseClaim)
        .where(
            ExpenseClaim.tenant_id == tenant_id,
            ExpenseClaim.id == claim_id,
        )
        .options(
            selectinload(ExpenseClaim.lines).selectinload(ExpenseClaimLine.receipts)
        )
    )
    if lock:
        # A copy already in the session must not hide a committed change.
        query = query.with_for_update().execution_options(populate_existing=True)
    row = db.scalar(query)
    if row is None:
        raise NotFound(f"expense claim {claim_id} was not found")
    return row


def _locked_claim_line(
    db: Session, *, scope: TenantScope, line_id: UUID
) -> tuple[ExpenseClaim, ExpenseClaimLine]:
    """The claim, then its line: every writer locks in that order."""
    found = (
        ExpenseClaimLine.tenant_id == scope.tenant_id,
        ExpenseClaimLine.id == line_id,
    )
    claim_id = db.scalar(select(ExpenseClaimLine.claim_id).where(*found))
    if claim_id is not None:
        claim = _claim(db, tenant_id=scope.tenant_id, claim_id=claim_id, lock=True)
        line = db.scalar(select(ExpenseClaimLine).where(*found).with_for_update())
        if line is not None:
            return claim, line
    raise NotFound(f"expense claim line {line_id} was not found")


def add_own_line(
    db: Session,
    *,
    scope: TenantScope,
    claim_id: UUID,
    line_id: UUID,
    draft: ClaimLineDraft,
    names: Mapping[str, Any] | None = None,
    card_line_id: UUID | None = None,
) -> ExpenseClaimLine:
    """One line more on a draft; the others and their receipts stay. The caller
    has established that the signed-in person is the claimant."""
    claim = _claim(db, tenant_id=scope.tenant_id, claim_id=claim_id, lock=True)
    _changeable(db, scope.tenant_id, claim_id)
    if claim.status != ClaimStatus.DRAFT:
        raise InvalidLifecycle("only a draft expense claim can be revised")
    if (claim.paid_by == PaidBy.COMPANY_CARD.value) != (card_line_id is not None):
        raise InvalidCommand(
            "a claim paid by company card takes lines from the card only"
        )
    category = _category(
        db, tenant_id=scope.tenant_id, category_id=draft.category_id, active=True
    )
    line = ExpenseClaimLine(
        id=line_id,
        tenant_id=scope.tenant_id,
        category_id=category.id,
        sequence=max((x.sequence for x in claim.lines), default=-1) + 1,
        description=_text(draft.description, field="line description", maximum=500),
        claimed_amount=_money(draft.claimed_amount, field="claimed_amount"),
        expense_date=draft.expense_date,
        tax_amount=_tax(draft.tax_amount, draft.claimed_amount),
        visit_id=draft.visit_id,
        project_id=draft.project_id,
        vehicle_id=draft.vehicle_id,
        card_line_id=card_line_id,
        vendor_name=draft.vendor_name if card_line_id else None,
        **(names or {}),
    )
    claim.lines.append(line)
    _lines_changed(claim)
    db.flush()
    return line


def remove_own_line(
    db: Session, *, scope: TenantScope, claim_id: UUID, line_id: UUID
) -> None:
    claim = _claim(db, tenant_id=scope.tenant_id, claim_id=claim_id, lock=True)
    _changeable(db, scope.tenant_id, claim_id)
    if claim.status != ClaimStatus.DRAFT:
        raise InvalidLifecycle("only a draft expense claim can be revised")
    line = next((x for x in claim.lines if x.id == line_id), None)
    if line is None:
        raise NotFound("That line is not on this claim.")
    for receipt in line.receipts:
        _release_receipt_file(db, scope=scope, receipt=receipt)
    if line.card_line_id is not None:
        from dotmac_expenses.cards import release_claim_line

        moves = release_claim_line(db, scope.tenant_id, line.id)
        if moves:
            steps.run(db, scope.tenant_id, moves)
        db.flush()  # the card line lets go before its claim line is deleted
    claim.lines.remove(line)
    _lines_changed(claim)
    db.flush()


def _lines_changed(claim: ExpenseClaim) -> None:
    claim.total_claimed_amount = sum(
        (x.claimed_amount for x in claim.lines), Decimal("0")
    )
    claim.total_approved_amount = None
    claim.evaluation_batch_id = None


def _release_receipt_file(
    db: Session, *, scope: TenantScope, receipt: ExpenseReceipt
) -> None:
    # held by its line; an earlier one by the receipt itself
    for record_type, record_id in (
        (_RECEIPT_RECORD, receipt.id),
        (_LINE_RECORD, receipt.claim_line_id),
    ):
        try:
            release_file_link(
                db,
                scope=scope,
                file_id=receipt.file_id,
                record_type=record_type,
                record_id=record_id,
            )
        except StoredFileNotFound:
            # Receipts recorded before files held every id may name unknown ones.
            return


def _written_down(tenant_id: UUID) -> Any:
    """Claims taken back after a payment: they stay approved, their liability
    written down to nothing, and hold no receipt against another (D-2075). One
    paid in another application still does: that money left."""
    paid_there = select(ClaimReceived.claim_id).where(
        ClaimReceived.tenant_id == tenant_id,
        ClaimReceived.claim_id.is_not(None),
        ClaimReceived.ended_there == "paid",
    )
    return select(ClaimLiability.claim_id).where(
        ClaimLiability.tenant_id == tenant_id,
        ClaimLiability.amount + ClaimLiability.amount_adjusted == 0,
        ClaimLiability.claim_id.not_in(paid_there),
    )


def receipt_used_on(
    db: Session,
    tenant_id: UUID,
    line_id: UUID,
    claim_id: UUID,
    sha256: str,
    *,
    received: bool,
) -> tuple[UUID, str | None, UUID] | None:
    """``(claim, its number, its claimant)`` of another line that stands on this
    file and may not be stood on twice, else None.

    Where the company has cards, any other line: a card claim and a person's
    claim can't both stand on one receipt. Without cards only where one of the
    two claims was sent by another application, which may be the same claim as
    one typed here: the lines of the claim itself do not count then.

    A receipt that arrived for a sent claim and is on no line of it counts too,
    with or without cards (``_on_a_sent_claim``)."""
    apart = told_apart(db, tenant_id, claim_id, sha256)
    query = (
        select(ExpenseClaim.id, ExpenseClaim.reference, ExpenseClaim.claimant_party_id)
        .select_from(ExpenseReceipt)
        .join(
            ExpenseClaimLine,
            (ExpenseClaimLine.tenant_id == ExpenseReceipt.tenant_id)
            & (ExpenseClaimLine.id == ExpenseReceipt.claim_line_id),
        )
        .join(
            ExpenseClaim,
            (ExpenseClaim.tenant_id == ExpenseClaimLine.tenant_id)
            & (ExpenseClaim.id == ExpenseClaimLine.claim_id),
        )
        .where(
            ExpenseReceipt.tenant_id == tenant_id,
            ExpenseReceipt.sha256 == sha256,
            ExpenseReceipt.claim_line_id != line_id,
            ExpenseClaim.id.not_in(apart),
            ExpenseClaim.id.not_in(_written_down(tenant_id)),
            ExpenseClaim.status.not_in(
                (
                    ClaimStatus.CANCELLED,
                    ClaimStatus.REJECTED,
                    ClaimStatus.APPROVAL_WITHDRAWN,
                )
            ),
        )
        .order_by(ExpenseClaim.reference, ExpenseClaim.id)
        .limit(1)
    )
    found = db.execute(query).first()
    if found is not None and (
        db.scalar(
            select(CompanyCard.id).where(CompanyCard.tenant_id == tenant_id).limit(1)
        )
        is None
    ):
        query = query.where(ExpenseClaim.id != claim_id)
        sent = select(ClaimReceived.claim_id).where(
            ClaimReceived.tenant_id == tenant_id, ClaimReceived.claim_id.is_not(None)
        )
        if (
            not received
            and db.scalar(sent.where(ClaimReceived.claim_id == claim_id)) is None
        ):
            query = query.where(ExpenseClaim.id.in_(sent))
        found = db.execute(query).first()
    if found is None:
        found = _on_a_sent_claim(db, tenant_id, claim_id, sha256)
    return None if found is None else (found[0], found[1], found[2])


def _on_a_sent_claim(db: Session, tenant_id: UUID, claim_id: UUID, sha256: str) -> Any:
    """Another claim another application sent, holding this content among the
    receipts that are on no line of it: a handed-in one (a receipt that arrived
    after the approval is never put on a line), or one said to be paid before a
    restore, which has no claim of ours: then ``(its own id, their number, its
    claimant)``."""
    from dotmac_expenses.claim_received import RECEIVED_TYPE  # it imports this

    apart = told_apart(db, tenant_id, claim_id, sha256)
    sent = (
        select(ExpenseClaim.id, ExpenseClaim.reference, ExpenseClaim.claimant_party_id)
        .join(
            ClaimReceived,
            (ClaimReceived.tenant_id == ExpenseClaim.tenant_id)
            & (ClaimReceived.claim_id == ExpenseClaim.id),
        )
        .where(
            ClaimReceived.tenant_id == tenant_id,
            ClaimReceived.standing == ReceivedState.HANDED_IN,
            ExpenseClaim.id != claim_id,
            ExpenseClaim.id.not_in(apart),
            ExpenseClaim.id.not_in(_written_down(tenant_id)),
            ExpenseClaim.status.not_in(
                (
                    ClaimStatus.CANCELLED,
                    ClaimStatus.REJECTED,
                    ClaimStatus.APPROVAL_WITHDRAWN,
                )
            ),
        )
        .order_by(ExpenseClaim.reference, ExpenseClaim.id)
        .limit(1)
    )
    paid = (
        select(ClaimReceived.id, ClaimReceived.number, ClaimReceived.claimant_party)
        .where(
            ClaimReceived.tenant_id == tenant_id,
            ClaimReceived.standing == ReceivedState.PAID_BEFORE,
            ClaimReceived.id.not_in(apart),
        )
        .order_by(ClaimReceived.number, ClaimReceived.id)
        .limit(1)
    )
    if db.execute(sent).first() is None and db.execute(paid).first() is None:
        return None
    holding = records_with_content(
        db,
        tenant_id=tenant_id,
        record_type=RECEIVED_TYPE,
        checksum_sha256=f"sha256:{sha256}",
    )
    if not holding:
        return None
    return (
        db.execute(sent.where(ClaimReceived.id.in_(holding))).first()
        or db.execute(paid.where(ClaimReceived.id.in_(holding))).first()
    )


def told_apart(db: Session, tenant_id: UUID, claim_id: UUID, sha256: str) -> set[UUID]:
    """What a person said is another expense than ``claim_id`` on this receipt
    (D-1969): claims of ours, or received claims that have none."""
    found: set[UUID] = set()
    for received_id, made, apart in db.execute(
        select(
            ClaimReceived.id, ClaimReceived.claim_id, ClaimReceived.receipts_apart
        ).where(
            ClaimReceived.tenant_id == tenant_id,
            ClaimReceived.receipts_apart.is_not(None),
        )
    ):
        mine = {received_id, made} - {None}
        for key in apart:
            other, _, held = key.partition(":")
            if held != sha256:
                continue
            if claim_id in mine:
                found.add(UUID(other))
            elif other == str(claim_id):
                found |= mine
    return found


def claims_with_receipt(
    db: Session, tenant_id: UUID, received: ClaimReceived, sha256: str
) -> tuple[list[ExpenseClaim], list[ClaimReceived]]:
    """Every other claim that stands and holds this content: on a line, and
    received claims that hold it on no line. None said to be another expense."""
    from dotmac_expenses.claim_received import RECEIVED_TYPE  # it imports this

    own = received.claim_id or received.id
    out = {own, received.id} | told_apart(db, tenant_id, own, sha256)
    ended = (
        ClaimStatus.CANCELLED,
        ClaimStatus.REJECTED,
        ClaimStatus.APPROVAL_WITHDRAWN,
    )
    gone = set(db.scalars(_written_down(tenant_id)))
    claims = list(
        db.scalars(
            select(ExpenseClaim)
            .join(
                ExpenseClaimLine,
                (ExpenseClaimLine.tenant_id == ExpenseClaim.tenant_id)
                & (ExpenseClaimLine.claim_id == ExpenseClaim.id),
            )
            .join(
                ExpenseReceipt,
                (ExpenseReceipt.tenant_id == ExpenseClaimLine.tenant_id)
                & (ExpenseReceipt.claim_line_id == ExpenseClaimLine.id),
            )
            .where(
                ExpenseClaim.tenant_id == tenant_id,
                ExpenseClaim.id.not_in(out | gone),
                ExpenseClaim.status.not_in(ended),
                ExpenseReceipt.sha256 == sha256,
            )
            .order_by(ExpenseClaim.reference, ExpenseClaim.id)
        ).unique()
    )
    holding = records_with_content(
        db,
        tenant_id=tenant_id,
        record_type=RECEIVED_TYPE,
        checksum_sha256=f"sha256:{sha256}",
    )
    rows = []
    for row in db.scalars(
        select(ClaimReceived)
        .where(
            ClaimReceived.tenant_id == tenant_id,
            ClaimReceived.id.in_(set(holding) - out),
            ClaimReceived.standing.in_(
                (ReceivedState.HANDED_IN, ReceivedState.PAID_BEFORE)
            ),
        )
        .order_by(ClaimReceived.number, ClaimReceived.id)
    ):
        if row.standing == ReceivedState.HANDED_IN:
            made = db.get(ExpenseClaim, row.claim_id)
            if made is None or made.status in ended or made.id in out | gone:
                continue
        rows.append(row)
    return claims, rows


def _may_read_claim(db: Session, tenant_id: UUID, person: UUID, claimant: UUID) -> bool:
    if person == claimant:
        return True
    now = person_now(db, tenant_id, person, STAFF)
    return now is not None and (now.all_permissions or CLAIMS_READ in now.permissions)


def _number_on_list(
    db: Session, tenant_id: UUID, claim_id: UUID, claimant: UUID
) -> bool:
    """A received claim's words are read by everyone who reads that list, and
    are answered back to the sender: another claim is named there only when it
    is the same claimant's own and each of those readers may read claims."""
    mine = db.scalar(
        select(ExpenseClaim.claimant_party_id).where(
            ExpenseClaim.tenant_id == tenant_id, ExpenseClaim.id == claim_id
        )
    )
    if mine != claimant:
        return False
    return may_list_number(db, tenant_id)


def may_list_number(db: Session, tenant_id: UUID) -> bool:
    """Everyone who reads the received claims may read claims."""
    readers = {x.id for x in holders(db, tenant_id, "expenses.claim_received.read")}
    return readers <= {x.id for x in holders(db, tenant_id, CLAIMS_READ)}


def wait_on_content(db: Session, tenant_id: UUID, sha256: str) -> None:
    """One at a time for a company and a content, to the end of the transaction:
    two at the same moment would each see no other. Taken after a claim's or a
    received claim's lock, never before one."""
    if db.get_bind().dialect.name == "postgresql":
        db.execute(
            select(
                func.pg_advisory_xact_lock(
                    func.hashtext(f"expense_receipt:{tenant_id}:{sha256}")
                )
            )
        )


def _receipt_not_used(
    db: Session,
    tenant_id: UUID,
    line: ExpenseClaimLine,
    sha256: str,
    *,
    actor: UUID | None = None,
) -> None:
    """One receipt file, one line (``receipt_used_on``). No ``actor``: the job
    attaching the receipts of a claim another application sent."""
    wait_on_content(db, tenant_id, sha256)
    found = receipt_used_on(
        db, tenant_id, line.id, line.claim_id, sha256, received=actor is None
    )
    if found is None:
        return
    _, number, claimant = found
    may = (
        _number_on_list(db, tenant_id, line.claim_id, claimant)
        if actor is None
        else _may_read_claim(db, tenant_id, actor, claimant)
    )
    said = "this receipt is already used on another claim"
    raise Conflict(f"{said} ({number})" if may and number else said)


def add_line_receipt(
    db: Session,
    *,
    scope: TenantScope,
    line_id: UUID,
    file_id: UUID,
    actor_party_id: UUID,
    recorded_at: datetime,
) -> ExpenseReceipt:
    """A file the claimant added to their line, already held by the line: the
    receipt row names it by the link it has; it is not linked a second time."""
    claim, line = _locked_claim_line(db, scope=scope, line_id=line_id)
    _changeable(db, scope.tenant_id, claim.id)
    if claim.claimant_party_id != actor_party_id:
        raise NotPermitted("only the claimant may attach a receipt to this claim")
    if claim.status != ClaimStatus.DRAFT:
        raise InvalidLifecycle("receipts can only be attached to a draft claim")
    stored = _hold_receipt_file(
        db, scope=scope, line=line, file_id=file_id, now=recorded_at
    )
    _receipt_not_used(
        db,
        scope.tenant_id,
        line,
        stored.checksum_sha256.removeprefix("sha256:"),
        actor=actor_party_id,
    )
    row = ExpenseReceipt(
        tenant_id=scope.tenant_id,
        claim_line_id=line.id,
        file_id=stored.file_id,
        original_filename=stored.original_filename,
        media_type=_text(stored.media_type, field="media_type", maximum=120),
        size_bytes=stored.size_bytes,
        sha256=stored.checksum_sha256.removeprefix("sha256:"),
        verification_status=ReceiptVerificationStatus.PENDING,
    )
    line.receipts.append(row)
    db.flush()
    return row


def drop_line_receipt(
    db: Session, *, scope: TenantScope, line_id: UUID, file_id: UUID
) -> None:
    """The person took the file away: its receipt row goes with it."""
    claim, line = _locked_claim_line(db, scope=scope, line_id=line_id)
    _changeable(db, scope.tenant_id, claim.id)
    if claim.status != ClaimStatus.DRAFT:
        raise InvalidLifecycle("receipts can only be changed on a draft claim")
    for row in [x for x in line.receipts if x.file_id == file_id]:
        line.receipts.remove(row)
    db.flush()


def _require_own_upload(
    db: Session,
    *,
    scope: TenantScope,
    claim: ExpenseClaim,
    file_id: UUID,
    actor_party_id: UUID,
) -> None:
    """A claimant attaches only a file they uploaded.

    Acting for a claimant needs a permission, and Expenses declares none, so it
    is refused.
    """
    if actor_party_id != claim.claimant_party_id:
        raise NotPermitted("only the claimant may attach a receipt to this claim")
    try:
        require_uploader(db, scope=scope, file_id=file_id, person_id=actor_party_id)
    except StoredFileNotFound as exc:
        raise NotFound(f"file {file_id} was not found") from exc
    except UploaderUnknown as exc:
        raise NotPermitted(
            f"file {file_id} has no recorded uploader; upload it again"
        ) from exc
    except NotTheUploader as exc:
        raise NotPermitted(f"file {file_id} was not uploaded by you") from exc


def _job(
    db: Session,
    tenant_id: UUID,
    actor: object,
    value: str,
    held: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """The line's job of the other application, with the person's own right."""
    try:
        person = UUID(str(actor))
    except ValueError:
        person = None
    return other_work.taken(
        db,
        tenant_id,
        person,
        ExpenseClaimLine,
        value,
        datetime.now(UTC),
        held=held,
    )


def _held(claim: ExpenseClaim, name: str) -> frozenset[UUID]:
    """What the claim's lines already name: a choice made earlier stays."""
    return frozenset(v for line in claim.lines if (v := getattr(line, name)))


def revise_claim(
    db: Session,
    *,
    scope: TenantScope,
    claim_id: UUID,
    command: ReviseClaim,
    actor_party_id: UUID | None = None,
) -> ExpenseClaim:
    claim = _claim(db, tenant_id=scope.tenant_id, claim_id=claim_id, lock=True)
    _changeable(db, scope.tenant_id, claim_id)
    if claim.status != ClaimStatus.DRAFT:
        raise InvalidLifecycle("only a draft expense claim can be revised")
    if claim.paid_by == PaidBy.COMPANY_CARD.value:
        # new lines would not name their card lines
        raise InvalidLifecycle(
            "a claim paid by company card is changed line by line, from the card"
        )
    if (
        command.expense_period_start is not None
        and command.expense_period_end is not None
        and command.expense_period_end < command.expense_period_start
    ):
        raise InvalidCommand("expense period end cannot be before its start")
    lines: list[tuple[Any, ...]] = []
    for draft in command.lines:
        category = _category(
            db,
            tenant_id=scope.tenant_id,
            category_id=draft.category_id,
            active=True,
        )
        lines.append(
            (
                category.id,
                _text(draft.description, field="line description", maximum=500),
                _money(draft.claimed_amount, field="claimed_amount"),
                draft.expense_date,
                _optional_text(draft.vendor_name, maximum=200),
                _optional_text(draft.notes, maximum=4000),
                _tax(draft.tax_amount, draft.claimed_amount),
                named(
                    db,
                    scope.tenant_id,
                    VISIT,
                    draft.visit_id,
                    actor=str(actor_party_id or ""),
                    held=_held(claim, "visit_id"),
                ),
                named(
                    db,
                    scope.tenant_id,
                    PROJECT,
                    draft.project_id,
                    actor=str(actor_party_id or ""),
                    held=_held(claim, "project_id"),
                ),
                named(
                    db,
                    scope.tenant_id,
                    VEHICLE,
                    draft.vehicle_id,
                    actor=str(actor_party_id or ""),
                    held=_held(claim, "vehicle_id"),
                ),
                _job(
                    db,
                    scope.tenant_id,
                    actor_party_id,
                    draft.other_work,
                    other_work.held_by(claim.lines),
                ),
            )
        )

    # Receipts are claim-line evidence, so replacing a draft line removes its
    # draft-only receipt metadata with it, and ends that receipt's use of its
    # file. Submitted lines never reach here.
    for old_line in claim.lines:
        for receipt in old_line.receipts:
            _release_receipt_file(db, scope=scope, receipt=receipt)
    claim.lines.clear()
    db.flush()
    claim.purpose = _text(command.purpose, field="claim purpose", maximum=500)
    claim.claim_date = command.claim_date
    claim.expense_period_start = command.expense_period_start
    claim.expense_period_end = command.expense_period_end
    claim.notes = _optional_text(command.notes, maximum=4000)
    claim.total_claimed_amount = sum((item[2] for item in lines), Decimal("0"))
    claim.total_approved_amount = None
    claim.evaluation_batch_id = None
    for sequence, line in enumerate(lines):
        claim.lines.append(
            ExpenseClaimLine(
                tenant_id=scope.tenant_id,
                category_id=line[0],
                sequence=sequence,
                description=line[1],
                claimed_amount=line[2],
                expense_date=line[3],
                vendor_name=line[4],
                notes=line[5],
                tax_amount=line[6],
                visit_id=line[7],
                project_id=line[8],
                vehicle_id=line[9],
                **line[10],
            )
        )
    db.flush()
    return claim


def revise_own_claim(
    db: Session,
    *,
    scope: TenantScope,
    claim_id: UUID,
    actor_party_id: UUID,
    purpose: str,
    lines: tuple[ClaimLineDraft, ...],
) -> ExpenseClaim:
    """The claimant changes what they ask for; dates and notes stay.

    ``actor_party_id`` is the authenticated person, never a value taken from a
    request.
    """
    claim = _claim(db, tenant_id=scope.tenant_id, claim_id=claim_id, lock=True)
    if claim.claimant_party_id != actor_party_id:
        raise NotFound("This claim is not there.")
    return revise_claim(
        db,
        scope=scope,
        claim_id=claim_id,
        actor_party_id=actor_party_id,
        command=ReviseClaim(
            purpose=purpose,
            claim_date=claim.claim_date,
            lines=lines,
            expense_period_start=claim.expense_period_start,
            expense_period_end=claim.expense_period_end,
            notes=claim.notes,
        ),
    )


def _hold_receipt_file(
    db: Session,
    *,
    scope: TenantScope,
    line: ExpenseClaimLine,
    file_id: UUID,
    now: datetime,
) -> LinkedFile:
    """The claim line holds the file, as where the person added it, so that the
    one guard of a line's files answers for every receipt."""
    # the line would be given its own link back: say it here
    if any(x.file_id == file_id for x in line.receipts):
        raise Conflict("that stored file is already attached to this claim line")
    try:
        return attach_file(
            db,
            scope=scope,
            file_id=file_id,
            record_type=_LINE_RECORD,
            record_id=line.id,
            now=now,
        )
    except StoredFileNotFound as exc:
        raise NotFound(f"file {file_id} was not found") from exc
    except InvalidFileState as exc:
        raise InvalidLifecycle(f"file {file_id} is not available") from exc
    except FileAlreadyLinked as exc:
        raise Conflict("that stored file is already in use") from exc


def attach_receipt(
    db: Session,
    *,
    scope: TenantScope,
    command: AttachReceipt,
    actor_party_id: UUID,
    actor_reference: str,
    recorded_at: datetime,
) -> ExpenseReceipt:
    # Accepted and checked, not kept: a receipt has its own immutable row.
    _text(actor_reference, field="actor_reference", maximum=255)
    if recorded_at.tzinfo is None:
        raise InvalidCommand("recorded_at must be timezone-aware")
    claim, line = _locked_claim_line(db, scope=scope, line_id=command.claim_line_id)
    _changeable(db, scope.tenant_id, claim.id)
    if claim.status != ClaimStatus.DRAFT:
        raise InvalidLifecycle("receipts can only be attached to a draft claim")
    _require_own_upload(
        db,
        scope=scope,
        claim=claim,
        file_id=command.file_id,
        actor_party_id=actor_party_id,
    )
    sha256 = command.sha256.strip().lower()
    if _SHA256_RE.fullmatch(sha256) is None:
        raise InvalidCommand("sha256 must be a 64-character lowercase hex digest")
    if command.size_bytes <= 0:
        raise InvalidCommand("size_bytes must be positive")
    _receipt_not_used(db, scope.tenant_id, line, sha256, actor=actor_party_id)
    currency = _currency(command.currency_code) if command.currency_code else None
    amount = _optional_money(
        command.gross_amount, field="gross_amount", allow_zero=True
    )
    row = ExpenseReceipt(
        tenant_id=scope.tenant_id,
        claim_line_id=line.id,
        file_id=command.file_id,
        original_filename=_text(
            command.original_filename, field="original_filename", maximum=255
        ),
        media_type=_text(command.media_type, field="media_type", maximum=120),
        size_bytes=command.size_bytes,
        sha256=sha256,
        receipt_number=_optional_text(command.receipt_number, maximum=100),
        merchant_name=_optional_text(command.merchant_name, maximum=200),
        issued_on=command.issued_on,
        gross_amount=amount,
        currency_code=currency,
        verification_status=ReceiptVerificationStatus.PENDING,
    )
    try:
        with _conflict_scope(db):
            _hold_receipt_file(
                db,
                scope=scope,
                line=line,
                file_id=command.file_id,
                now=recorded_at,
            )
            line.receipts.append(row)
            db.flush()
    except IntegrityError as exc:
        raise Conflict(
            "that stored file is already attached to this claim line"
        ) from exc
    return row


def attach_stored_receipt(
    db: Session,
    *,
    scope: TenantScope,
    command: AttachStoredReceipt,
    actor_party_id: UUID,
    actor_reference: str,
    recorded_at: datetime,
) -> ExpenseReceipt:
    """Attach a stored file as a receipt, in the caller's transaction.

    ``dotmac-files`` refuses a file of another tenant, a missing or unavailable
    one and one another record uses, and supplies the name, type, size and hash.
    The receipt and the file's use commit or fail together.

    ``actor_party_id`` is the authenticated person, never a value taken from a
    request. It must be the claimant, and the claimant must have uploaded the
    file.
    """
    _text(actor_reference, field="actor_reference", maximum=255)
    if recorded_at.tzinfo is None:
        raise InvalidCommand("recorded_at must be timezone-aware")
    claim, line = _locked_claim_line(db, scope=scope, line_id=command.claim_line_id)
    _changeable(db, scope.tenant_id, claim.id)
    if claim.status != ClaimStatus.DRAFT:
        raise InvalidLifecycle("receipts can only be attached to a draft claim")
    _require_own_upload(
        db,
        scope=scope,
        claim=claim,
        file_id=command.file_id,
        actor_party_id=actor_party_id,
    )
    currency = _currency(command.currency_code) if command.currency_code else None
    amount = _optional_money(
        command.gross_amount, field="gross_amount", allow_zero=True
    )
    with _conflict_scope(db):
        stored = _hold_receipt_file(
            db, scope=scope, line=line, file_id=command.file_id, now=recorded_at
        )
        _receipt_not_used(
            db,
            scope.tenant_id,
            line,
            stored.checksum_sha256.removeprefix("sha256:"),
            actor=actor_party_id,
        )
        row = ExpenseReceipt(
            tenant_id=scope.tenant_id,
            claim_line_id=line.id,
            file_id=stored.file_id,
            original_filename=stored.original_filename,
            media_type=_text(stored.media_type, field="media_type", maximum=120),
            size_bytes=stored.size_bytes,
            sha256=stored.checksum_sha256.removeprefix("sha256:"),
            receipt_number=_optional_text(command.receipt_number, maximum=100),
            merchant_name=_optional_text(command.merchant_name, maximum=200),
            issued_on=command.issued_on,
            gross_amount=amount,
            currency_code=currency,
            verification_status=ReceiptVerificationStatus.PENDING,
        )
        line.receipts.append(row)
        db.flush()
    return row


def attach_received_receipt(
    db: Session,
    *,
    scope: TenantScope,
    line: ExpenseClaimLine,
    file_id: UUID,
    recorded_at: datetime,
) -> None:
    """The receipt of a claim another application sent: the file already hangs
    on the line. Only the job making that claim does this; a person attaches only
    what they uploaded (``_require_own_upload``)."""
    if not claim_ground.acting(line.claim_id):
        raise NotPermitted("only the claimant may attach a receipt to this claim")
    stored = _hold_receipt_file(
        db, scope=scope, line=line, file_id=file_id, now=recorded_at
    )
    sha256 = stored.checksum_sha256.removeprefix("sha256:")
    _receipt_not_used(db, scope.tenant_id, line, sha256)
    line.receipts.append(
        ExpenseReceipt(
            tenant_id=scope.tenant_id,
            claim_line_id=line.id,
            file_id=stored.file_id,
            original_filename=stored.original_filename,
            media_type=_text(stored.media_type, field="media_type", maximum=120),
            size_bytes=stored.size_bytes,
            sha256=sha256,
            verification_status=ReceiptVerificationStatus.PENDING,
        )
    )
    db.flush()


def _changeable(db: Session, tenant_id: UUID, claim_id: UUID) -> None:
    """A claim made from another application's is changed by its approvers only:
    anything else could pay twice, or pay what nobody there approved."""
    from dotmac_expenses import claim_received  # it imports this

    if why := claim_received.closed_to_people(db, tenant_id, claim_id):
        raise InvalidLifecycle(why)


def record_receipt_verification(
    db: Session,
    *,
    scope: TenantScope,
    receipt_id: UUID,
    status: ReceiptVerificationStatus,
    verification_reference: str,
    verified_at: datetime,
) -> ExpenseReceipt:
    row = db.scalar(
        select(ExpenseReceipt)
        .where(
            ExpenseReceipt.tenant_id == scope.tenant_id,
            ExpenseReceipt.id == receipt_id,
        )
        .with_for_update()
    )
    if row is None:
        raise NotFound(f"expense receipt {receipt_id} was not found")
    if row.verification_status != ReceiptVerificationStatus.PENDING:
        if row.verification_status == status and row.verification_reference == (
            verification_reference.strip()
        ):
            return row
        raise Conflict("receipt verification has already been recorded")
    if status == ReceiptVerificationStatus.PENDING:
        raise InvalidCommand("verification outcome must be verified or rejected")
    row.verification_status = status
    row.verification_reference = _text(
        verification_reference, field="verification_reference", maximum=255
    )
    row.verified_at = verified_at
    db.flush()
    return row


def _period_bounds(period: LimitPeriod, reference: date) -> tuple[date, date]:
    if period == LimitPeriod.DAY:
        return reference, reference
    if period == LimitPeriod.WEEK:
        start = reference - timedelta(days=reference.weekday())
        return start, start + timedelta(days=6)
    if period == LimitPeriod.MONTH:
        start = reference.replace(day=1)
        next_month = (
            date(reference.year + 1, 1, 1)
            if reference.month == 12
            else date(reference.year, reference.month + 1, 1)
        )
        return start, next_month - timedelta(days=1)
    if period == LimitPeriod.QUARTER:
        first_month = ((reference.month - 1) // 3) * 3 + 1
        start = date(reference.year, first_month, 1)
        if first_month == 10:
            next_quarter = date(reference.year + 1, 1, 1)
        else:
            next_quarter = date(reference.year, first_month + 3, 1)
        return start, next_quarter - timedelta(days=1)
    if period == LimitPeriod.YEAR:
        return date(reference.year, 1, 1), date(reference.year, 12, 31)
    return reference, reference


def _evaluation_result(action: LimitAction, exceeded: bool) -> EvaluationResult:
    if not exceeded:
        return EvaluationResult.PASSED
    return {
        LimitAction.WARN: EvaluationResult.WARNING,
        LimitAction.REQUIRE_APPROVAL: EvaluationResult.APPROVAL_REQUIRED,
        LimitAction.BLOCK: EvaluationResult.BLOCKED,
    }[action]


def _fingerprint(parts: dict[str, object]) -> str:
    payload = json.dumps(parts, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _evaluation(
    db: Session,
    *,
    tenant_id: UUID,
    batch_id: UUID,
    policy_id: UUID | None,
    rule_id: UUID | None,
    claim_id: UUID | None,
    claim_line_id: UUID | None,
    result: EvaluationResult,
    reason_code: str,
    actual_amount: Decimal,
    limit_amount: Decimal | None,
    period_start: date | None,
    period_end: date | None,
    evaluated_at: datetime,
) -> ExpensePolicyEvaluation:
    fingerprint = _fingerprint(
        {
            "batch": batch_id,
            "policy": policy_id,
            "rule": rule_id,
            "claim": claim_id,
            "claim_line": claim_line_id,
            "result": result.value,
            "reason": reason_code,
            "actual": str(actual_amount),
            "limit": str(limit_amount) if limit_amount is not None else None,
            "start": period_start,
            "end": period_end,
        }
    )
    row = ExpensePolicyEvaluation(
        tenant_id=tenant_id,
        batch_id=batch_id,
        policy_id=policy_id,
        rule_id=rule_id,
        claim_id=claim_id,
        claim_line_id=claim_line_id,
        result=result,
        reason_code=reason_code,
        actual_amount=actual_amount,
        limit_amount=limit_amount,
        period_start=period_start,
        period_end=period_end,
        fingerprint=fingerprint,
        evaluated_at=evaluated_at,
    )
    db.add(row)
    return row


def _active_rules(
    db: Session,
    *,
    tenant_id: UUID,
    currency_code: str,
    on_date: date,
    target: PolicyTarget,
    context: PolicyContext,
) -> list[tuple[ExpensePolicy, ExpensePolicyRule]]:
    normalized_keys = {
        _applicability_key(value) for value in context.applicability_keys
    }
    normalized_keys.discard(None)
    rules = list(
        db.execute(
            select(ExpensePolicy, ExpensePolicyRule)
            .join(
                ExpensePolicyRule,
                and_(
                    ExpensePolicyRule.tenant_id == ExpensePolicy.tenant_id,
                    ExpensePolicyRule.policy_id == ExpensePolicy.id,
                ),
            )
            .where(
                ExpensePolicy.tenant_id == tenant_id,
                ExpensePolicy.status == PolicyStatus.PUBLISHED,
                ExpensePolicy.currency_code == currency_code,
                ExpensePolicy.effective_from <= on_date,
                or_(
                    ExpensePolicy.effective_to.is_(None),
                    ExpensePolicy.effective_to >= on_date,
                ),
                ExpensePolicyRule.target == target,
            )
            .order_by(ExpensePolicyRule.priority, ExpensePolicyRule.code)
        )
    )
    return [
        (policy, rule)
        for policy, rule in rules
        if rule.applicability_key is None or rule.applicability_key in normalized_keys
    ]


def _historical_usage(
    db: Session,
    *,
    tenant_id: UUID,
    party_id: UUID,
    category_id: UUID | None,
    start: date,
    end: date,
    exclude_id: UUID,
    currency_code: str,
) -> Decimal:
    statuses = (ClaimStatus.SUBMITTED, ClaimStatus.APPROVED)
    if category_id is None:
        value = db.scalar(
            select(func.coalesce(func.sum(ExpenseClaim.total_claimed_amount), 0)).where(
                ExpenseClaim.tenant_id == tenant_id,
                ExpenseClaim.currency_code == currency_code,
                ExpenseClaim.claimant_party_id == party_id,
                ExpenseClaim.id != exclude_id,
                ExpenseClaim.status.in_(statuses),
                ExpenseClaim.claim_date >= start,
                ExpenseClaim.claim_date <= end,
            )
        )
    else:
        value = db.scalar(
            select(func.coalesce(func.sum(ExpenseClaimLine.claimed_amount), 0))
            .join(
                ExpenseClaim,
                and_(
                    ExpenseClaim.tenant_id == ExpenseClaimLine.tenant_id,
                    ExpenseClaim.id == ExpenseClaimLine.claim_id,
                ),
            )
            .where(
                ExpenseClaim.tenant_id == tenant_id,
                ExpenseClaim.currency_code == currency_code,
                ExpenseClaim.claimant_party_id == party_id,
                ExpenseClaim.id != exclude_id,
                ExpenseClaim.status.in_(statuses),
                ExpenseClaim.claim_date >= start,
                ExpenseClaim.claim_date <= end,
                ExpenseClaimLine.category_id == category_id,
            )
        )
    return Decimal(value or 0).quantize(_MONEY_QUANTUM, rounding=DEFAULT_ROUNDING)


def _roles_of(db: Session, tenant_id: UUID, party_id: UUID) -> frozenset[str]:
    """The roles the claimant holds: what a rule's "applies to" names."""
    return frozenset(
        db.scalars(
            select(Role.slug)
            .join(
                PartyRoleGrant,
                (PartyRoleGrant.tenant_id == Role.tenant_id)
                & (PartyRoleGrant.role_id == Role.id),
            )
            .where(
                PartyRoleGrant.tenant_id == tenant_id,
                PartyRoleGrant.party_id == party_id,
            )
        )
    )


def _category_result(exceeded: bool, then: str) -> EvaluationResult:
    if not exceeded:
        return EvaluationResult.PASSED
    if then == Beyond.WARN:
        return EvaluationResult.WARNING
    return EvaluationResult.BLOCKED


def _unexplained(claim: ExpenseClaim, rows: Sequence[Any]) -> bool:
    """Whether a category's warning has no reason on a line it is about."""
    lines = {line.id: line for line in claim.lines}
    for row in rows:
        if row.result != EvaluationResult.WARNING or not (
            row.reason_code.startswith("category.")
            or row.reason_code == "receipt.required"
        ):
            continue
        if row.claim_line_id is not None:
            if not (lines[row.claim_line_id].notes or "").strip():
                return True
        elif not any((line.notes or "").strip() for line in claim.lines):
            return True
    return False


def _evaluate_subject(
    db: Session,
    *,
    tenant_id: UUID,
    target: PolicyTarget,
    subject: ExpenseClaim,
    context: PolicyContext,
    batch_id: UUID,
    evaluated_at: datetime,
) -> list[ExpensePolicyEvaluation]:
    subject_id = subject.id
    currency_code = subject.currency_code
    reference_date = subject.claim_date
    party_id = subject.claimant_party_id
    total = subject.total_claimed_amount
    claim_id = subject.id
    lines = tuple(
        _EvaluationLine(
            id=line.id,
            category_id=line.category_id,
            amount=line.claimed_amount,
            occurred_on=line.expense_date,
            has_usable_receipt=is_proven(line),
        )
        for line in subject.lines
    )
    evaluations: list[ExpensePolicyEvaluation] = []

    for policy, rule in _active_rules(
        db,
        tenant_id=tenant_id,
        currency_code=currency_code,
        on_date=reference_date,
        target=target,
        context=PolicyContext(
            context.applicability_keys | _roles_of(db, tenant_id, party_id)
        ),
    ):
        matching = [
            line
            for line in lines
            if rule.category_id is None or line.category_id == rule.category_id
        ]
        if rule.category_id is not None and not matching:
            continue
        if rule.period == LimitPeriod.TRANSACTION and rule.category_id is not None:
            observations: list[tuple[Decimal, UUID | None]] = [
                (line.amount, line.id) for line in matching
            ]
            start = end = reference_date
        else:
            current = (
                total
                if rule.category_id is None
                else sum(
                    (line.amount for line in matching),
                    Decimal("0"),
                )
            )
            start, end = _period_bounds(rule.period, reference_date)
            if rule.period != LimitPeriod.TRANSACTION:
                current += _historical_usage(
                    db,
                    tenant_id=tenant_id,
                    party_id=party_id,
                    currency_code=currency_code,
                    category_id=rule.category_id,
                    start=start,
                    end=end,
                    exclude_id=subject_id,
                )
            observations = [(current, None)]
        for actual, line_id in observations:
            result = _evaluation_result(rule.action, actual > rule.limit_amount)
            evaluations.append(
                _evaluation(
                    db,
                    tenant_id=tenant_id,
                    batch_id=batch_id,
                    policy_id=policy.id,
                    rule_id=rule.id,
                    claim_id=claim_id,
                    claim_line_id=line_id,
                    result=result,
                    reason_code=f"policy.{rule.code.lower()}",
                    actual_amount=actual,
                    limit_amount=rule.limit_amount,
                    period_start=start,
                    period_end=end,
                    evaluated_at=evaluated_at,
                )
            )

    categories = {
        row.id: row
        for row in db.scalars(
            select(ExpenseCategory).where(
                ExpenseCategory.tenant_id == tenant_id,
                ExpenseCategory.id.in_({line.category_id for line in lines}),
            )
        )
    }
    for line in lines:
        category = categories[line.category_id]
        amount = line.amount
        if category.max_amount_per_line is not None:
            result = _category_result(
                amount > category.max_amount_per_line, category.over_limit
            )
            evaluations.append(
                _evaluation(
                    db,
                    tenant_id=tenant_id,
                    batch_id=batch_id,
                    policy_id=None,
                    rule_id=None,
                    claim_id=claim_id,
                    claim_line_id=line.id,
                    result=result,
                    reason_code="category.line_limit",
                    actual_amount=amount,
                    limit_amount=category.max_amount_per_line,
                    period_start=reference_date,
                    period_end=reference_date,
                    evaluated_at=evaluated_at,
                )
            )
    for category_id, category in categories.items():
        if category.max_amount_per_claim is None:
            continue
        amount = sum(
            (line.amount for line in lines if line.category_id == category_id),
            Decimal("0"),
        )
        result = _category_result(
            amount > category.max_amount_per_claim, category.over_limit
        )
        evaluations.append(
            _evaluation(
                db,
                tenant_id=tenant_id,
                batch_id=batch_id,
                policy_id=None,
                rule_id=None,
                claim_id=claim_id,
                claim_line_id=None,
                result=result,
                reason_code="category.claim_limit",
                actual_amount=amount,
                limit_amount=category.max_amount_per_claim,
                period_start=reference_date,
                period_end=reference_date,
                evaluated_at=evaluated_at,
            )
        )
    for line in lines:
        category = categories[line.category_id]
        requires = category.requires_receipt and (
            category.receipt_threshold is None
            or line.amount >= category.receipt_threshold
        )
        if requires and not line.has_usable_receipt:
            evaluations.append(
                _evaluation(
                    db,
                    tenant_id=tenant_id,
                    batch_id=batch_id,
                    policy_id=None,
                    rule_id=None,
                    claim_id=claim_id,
                    claim_line_id=line.id,
                    result=_category_result(True, category.missing_receipt),
                    reason_code="receipt.required",
                    actual_amount=line.amount,
                    limit_amount=category.receipt_threshold,
                    period_start=line.occurred_on,
                    period_end=line.occurred_on,
                    evaluated_at=evaluated_at,
                )
            )
    db.flush()
    return evaluations


def _finding(row: ExpensePolicyEvaluation) -> EvaluationFinding:
    return EvaluationFinding(
        evaluation_id=row.id,
        result=row.result,
        reason_code=row.reason_code,
        actual_amount=row.actual_amount,
        limit_amount=row.limit_amount,
        rule_id=row.rule_id,
        line_id=row.claim_line_id,
    )


def _submit_claim(
    db: Session,
    *,
    scope: TenantScope,
    claim_id: UUID,
    context: PolicyContext,
    actor_reference: str,
    submitted_at: datetime,
    proof: steps.Proof | None = None,
) -> SubmissionOutcome:
    claim = _claim(db, tenant_id=scope.tenant_id, claim_id=claim_id, lock=True)
    if claim.status != ClaimStatus.DRAFT:
        raise InvalidLifecycle("only a draft expense claim can be submitted")
    if not claim.lines:
        raise InvalidCommand("add a line before handing the claim in")
    batch_id = uuid.uuid4()
    evaluations = _evaluate_subject(
        db,
        tenant_id=scope.tenant_id,
        target=PolicyTarget.CLAIM,
        subject=claim,
        context=context,
        batch_id=batch_id,
        evaluated_at=submitted_at,
    )
    claim.evaluation_batch_id = batch_id
    blocked = any(row.result == EvaluationResult.BLOCKED for row in evaluations)
    if not blocked and _unexplained(claim, evaluations):
        raise InvalidCommand(
            "say on the line why it is over its limit or has no receipt"
        )
    approval_required = any(
        row.result == EvaluationResult.APPROVAL_REQUIRED for row in evaluations
    )
    if not blocked:
        old = claim.status
        steps.run(
            db,
            scope.tenant_id,
            [
                steps.Step(
                    claim,
                    ClaimStatus.SUBMITTED,
                    "claim_submitted",
                    SUBMIT_PERMISSION,
                    {"submitted_at": submitted_at},
                    proof=proof,
                    own=(ExpenseClaim, "submit"),
                )
            ],
        )
        _event(
            db,
            tenant_id=scope.tenant_id,
            claim_id=claim.id,
            from_status=old.value,
            to_status=ClaimStatus.SUBMITTED.value,
            actor_reference=actor_reference,
            occurred_at=submitted_at,
        )
    db.flush()
    return SubmissionOutcome(
        subject_id=claim.id,
        status=claim.status.value,
        evaluation_batch_id=batch_id,
        blocked=blocked,
        approval_required=approval_required,
        evaluations=tuple(_finding(row) for row in evaluations),
    )


def _decide_claim(
    db: Session,
    *,
    scope: TenantScope,
    claim: ExpenseClaim,
    command: ApplyDecision,
    actor_reference: str,
    decided_at: datetime,
    proof: steps.Proof,
    then: Callable[[], None] | None = None,
) -> ExpenseClaim:
    """The claim's own decision transition, on a claim already locked."""
    target = (
        ClaimStatus.APPROVED
        if command.decision == Decision.APPROVED
        else ClaimStatus.REJECTED
    )
    decision_reference = _text(
        command.decision_reference, field="decision_reference", maximum=255
    )
    if claim.status == target and claim.decision_reference == decision_reference:
        return claim
    if claim.status != ClaimStatus.SUBMITTED:
        raise InvalidLifecycle("only a submitted expense claim can be decided")
    if command.decision == Decision.REJECTED and not _optional_text(
        command.reason, maximum=4000
    ):
        raise InvalidCommand("a rejected claim needs a reason")
    if command.decision == Decision.APPROVED:
        supplied = {item.line_id: item.amount for item in command.approved_lines}
        if len(supplied) != len(command.approved_lines):
            raise InvalidCommand("approved line ids must be unique")
        reasons = {
            item.line_id: item.reason.strip()[:500] for item in command.approved_lines
        }
        if claim.paid_by == PaidBy.COMPANY_CARD.value and any(
            supplied.get(line.id, line.claimed_amount) != line.claimed_amount
            or line.approved_amount not in (None, line.claimed_amount)
            for line in claim.lines
        ):
            raise InvalidCommand(_CARD_NOT_LOWERED)
        line_ids = {line.id for line in claim.lines}
        unknown = supplied.keys() - line_ids
        if unknown:
            raise NotFound(f"approved line {next(iter(unknown))} was not found")
        total = Decimal("0")
        for line in claim.lines:
            approved = _money(
                supplied.get(line.id, line.claimed_amount),
                field="approved amount",
                allow_zero=True,
            )
            if approved > line.claimed_amount:
                raise InvalidCommand("approved amount cannot exceed claimed amount")
            line.approved_amount = approved
            said = reasons.get(line.id) or line.lowered_reason
            line.lowered_reason = said if approved < line.claimed_amount else None
            total += approved
        claim.total_approved_amount = total
        # The database allows this one projection while the parent is still
        # submitted. Flush it before advancing the guarded parent transition.
        db.flush()
    else:
        for line in claim.lines:
            line.approved_amount = line.lowered_reason = None
        claim.total_approved_amount = None
    let_go = [] if command.decision == Decision.APPROVED else _let_go(db, claim)
    old = claim.status
    approved = target == ClaimStatus.APPROVED
    steps.run(
        db,
        scope.tenant_id,
        [
            steps.Step(
                claim,
                target,
                "claim_approved" if approved else "claim_rejected",
                APPROVE_PERMISSION,
                {
                    "decision_reference": decision_reference,
                    "decision_reason": _optional_text(command.reason, maximum=4000),
                    "decided_at": decided_at,
                },
                proof,
            ),
            *let_go,
        ],
        then=then,
    )
    _event(
        db,
        tenant_id=scope.tenant_id,
        claim_id=claim.id,
        from_status=old.value,
        to_status=target.value,
        actor_reference=actor_reference,
        occurred_at=decided_at,
        decision_reference=decision_reference,
        reason=command.reason,
    )
    db.flush()
    return claim


_CARD_NOT_LOWERED = (
    "the company has already paid this: approve it as claimed or reject it, and "
    "say what was private on the card line"
)


def _let_go(db: Session, claim: ExpenseClaim) -> list[steps.Step]:
    """What the claim's card lines do when it lets them go."""
    if claim.paid_by != PaidBy.COMPANY_CARD.value:
        return []
    from dotmac_expenses.cards import release_claim

    return release_claim(db, claim)


def lower_claim_lines(
    db: Session, *, claim: ExpenseClaim, lines: tuple[ApprovedLineAmount, ...]
) -> None:
    """What an approver allows of a submitted claim, kept on its lines. It only
    goes down: a later approver starts from what an earlier one allowed."""
    held = {line.id: line for line in claim.lines}
    if claim.paid_by == PaidBy.COMPANY_CARD.value and any(
        item.line_id in held and item.amount != held[item.line_id].claimed_amount
        for item in lines
    ):
        raise InvalidCommand(_CARD_NOT_LOWERED)
    if len({item.line_id for item in lines}) != len(lines):
        raise InvalidCommand("approved line ids must be unique")
    for item in lines:
        line = held.get(item.line_id)
        if line is None:
            raise NotFound(f"approved line {item.line_id} was not found")
        allowed = line.approved_amount
        if allowed is None:
            allowed = line.claimed_amount
        amount = _money(item.amount, field="approved amount", allow_zero=True)
        if amount > allowed:
            raise InvalidCommand(f"not more than {allowed} can be approved")
        if amount == allowed:
            continue
        reason = item.reason.strip()[:500]
        if not reason:
            raise InvalidCommand("say why a line is lowered")
        line.approved_amount, line.lowered_reason = amount, reason
    left = (
        line.claimed_amount if line.approved_amount is None else line.approved_amount
        for line in held.values()
    )
    if not sum(left, Decimal("0")):
        raise InvalidCommand("to approve nothing of a claim, reject it")
    db.flush()


def resubmit_claim(
    db: Session,
    *,
    scope: TenantScope,
    claim_id: UUID,
    actor_reference: str,
    recorded_at: datetime,
) -> ExpenseClaim:
    claim = _claim(db, tenant_id=scope.tenant_id, claim_id=claim_id, lock=True)
    _changeable(db, scope.tenant_id, claim_id)
    if claim.status != ClaimStatus.REJECTED:
        raise InvalidLifecycle("only a rejected claim can return to draft")
    taken: list[steps.Step] = []
    if claim.paid_by == PaidBy.COMPANY_CARD.value:
        from dotmac_expenses.cards import retake_claim

        taken = retake_claim(db, claim)
    return _return_to_draft(
        db,
        scope=scope,
        claim=claim,
        actor_reference=actor_reference,
        recorded_at=recorded_at,
        reason="claim reopened for revision",
        also=taken,
    )


def _return_to_draft(
    db: Session,
    *,
    scope: TenantScope,
    claim: ExpenseClaim,
    actor_reference: str,
    recorded_at: datetime,
    reason: str,
    right: str = "",
    proof: steps.Proof | None = None,
    also: Sequence[steps.Step] = (),
) -> ExpenseClaim:
    """Back to a draft: reopened after a refusal, or returned because its
    approval was sent back or ended."""
    old = claim.status
    steps.run(
        db,
        scope.tenant_id,
        [
            steps.Step(
                claim,
                ClaimStatus.DRAFT,
                "claim_reopened" if old == ClaimStatus.REJECTED else "claim_returned",
                right or SUBMIT_PERMISSION,
                proof=proof,
                own=(ExpenseClaim, "reopen") if old == ClaimStatus.REJECTED else None,
            ),
            *also,
        ],
    )
    claim.approval_run_id = None
    claim.decision_reference = None
    claim.decision_reason = None
    claim.decided_at = None
    claim.total_approved_amount = None
    claim.evaluation_batch_id = None
    for line in claim.lines:
        line.approved_amount = line.lowered_reason = None
    _event(
        db,
        tenant_id=scope.tenant_id,
        claim_id=claim.id,
        from_status=old.value,
        to_status=ClaimStatus.DRAFT.value,
        actor_reference=actor_reference,
        occurred_at=recorded_at,
        reason=reason,
    )
    db.flush()
    return claim


def cancel_claim(
    db: Session,
    *,
    scope: TenantScope,
    claim_id: UUID,
    actor_reference: str,
    cancelled_at: datetime,
    reason: str | None = None,
) -> ExpenseClaim:
    claim = _claim(db, tenant_id=scope.tenant_id, claim_id=claim_id, lock=True)
    if claim.status == ClaimStatus.CANCELLED:
        return claim
    if claim.status not in {ClaimStatus.DRAFT, ClaimStatus.SUBMITTED}:
        raise InvalidLifecycle("only a draft or submitted claim can be cancelled")
    if claim.status == ClaimStatus.SUBMITTED and claim.approval_run_id is not None:
        raise InvalidLifecycle("withdraw this claim through its approval process")
    return _cancel_claim(
        db,
        scope=scope,
        claim=claim,
        actor_reference=actor_reference,
        cancelled_at=cancelled_at,
        reason=reason,
    )


def _cancel_claim(
    db: Session,
    *,
    scope: TenantScope,
    claim: ExpenseClaim,
    actor_reference: str,
    cancelled_at: datetime,
    reason: str | None,
) -> ExpenseClaim:
    from dotmac_expenses import claim_received  # it imports this

    # ended there: cancelling it is how it is refused here
    if not claim_received.why_ended(db, scope.tenant_id, claim.id):
        _changeable(db, scope.tenant_id, claim.id)
    old = claim.status
    steps.run(
        db,
        scope.tenant_id,
        [
            steps.Step(
                claim,
                ClaimStatus.CANCELLED,
                "claim_cancelled",
                SUBMIT_PERMISSION,
                {"cancelled_at": cancelled_at},
                own=(ExpenseClaim, "cancel"),
            ),
            *_let_go(db, claim),
        ],
    )
    _event(
        db,
        tenant_id=scope.tenant_id,
        claim_id=claim.id,
        from_status=old.value,
        to_status=ClaimStatus.CANCELLED.value,
        actor_reference=actor_reference,
        occurred_at=cancelled_at,
        reason=reason,
    )
    db.flush()
    return claim


def withdraw_claim_approval(
    db: Session,
    *,
    scope: TenantScope,
    claim_id: UUID,
    actor_reference: str,
    decision_reference: str,
    withdrawn_at: datetime,
    reason: str,
    also: Sequence[steps.Step] = (),
    then: Callable[[], None] | None = None,
    proof: steps.Proof | None = None,
) -> ExpenseClaim:
    """``also``: what moves with it, in the one command; ``then``: its entries."""
    claim = _claim(db, tenant_id=scope.tenant_id, claim_id=claim_id, lock=True)
    if claim.status == ClaimStatus.APPROVAL_WITHDRAWN:
        moves = also or ([steps.kept(claim, CANCEL_PERMISSION)] if then else [])
        steps.run(db, scope.tenant_id, moves, then=then)
        return claim
    if claim.status != ClaimStatus.APPROVED:
        raise InvalidLifecycle("only an approved claim can have approval withdrawn")
    if why := claim_sending.why_closed_here(db, scope.tenant_id, claim.id):
        raise InvalidLifecycle(why)
    if (
        db.scalar(
            select(ClaimLiability.id)
            .where(
                ClaimLiability.tenant_id == scope.tenant_id,
                ClaimLiability.claim_id == claim.id,
                ClaimLiability.status != ClaimLiabilityStatus.REVERSED.value,
            )
            .limit(1)
        )
        is not None
    ):
        # a2 tightening: an accepted claim owes the claimant; reverse the
        # acceptance first.
        raise refuse(
            InvalidLifecycle,
            "a claim with a live liability cannot have its approval withdrawn",
            RefusalCode.CLAIM_HAS_LIABILITY,
        )
    old = claim.status
    steps.run(
        db,
        scope.tenant_id,
        [
            steps.Step(
                claim,
                ClaimStatus.APPROVAL_WITHDRAWN,
                "claim_approval_withdrawn",
                CANCEL_PERMISSION,
                {
                    "decision_reference": _text(
                        decision_reference, field="decision_reference", maximum=255
                    ),
                    "decision_reason": _text(
                        reason, field="withdrawal reason", maximum=4000
                    ),
                    "decided_at": withdrawn_at,
                },
                proof=proof,
            ),
            *also,
            *_let_go(db, claim),
        ],
        then=then,
    )
    _event(
        db,
        tenant_id=scope.tenant_id,
        claim_id=claim.id,
        from_status=old.value,
        to_status=ClaimStatus.APPROVAL_WITHDRAWN.value,
        actor_reference=actor_reference,
        occurred_at=withdrawn_at,
        decision_reference=decision_reference,
        reason=reason,
    )
    db.flush()
    return claim


def reimbursement_eligibility(
    db: Session, *, scope: TenantScope, claim_id: UUID
) -> ReimbursementEligibility:
    claim = _claim(db, tenant_id=scope.tenant_id, claim_id=claim_id)
    reasons: list[str] = []
    if claim.status != ClaimStatus.APPROVED:
        reasons.append("claim.not_approved")
    approved = claim.total_approved_amount or Decimal("0")
    if approved <= 0:
        reasons.append("claim.no_approved_amount")
    categories = {
        row.id: row
        for row in db.scalars(
            select(ExpenseCategory).where(
                ExpenseCategory.tenant_id == scope.tenant_id,
                ExpenseCategory.id.in_({line.category_id for line in claim.lines}),
            )
        )
    }
    for line in claim.lines:
        category = categories[line.category_id]
        requires = category.requires_receipt and (
            category.receipt_threshold is None
            or line.claimed_amount >= category.receipt_threshold
        )
        if requires and not is_proven(line):
            reasons.append(f"receipt.missing:{line.id}")
    if claim.evaluation_batch_id is None:
        reasons.append("policy.not_evaluated")
    else:
        blocked = db.scalar(
            select(func.count())
            .select_from(ExpensePolicyEvaluation)
            .where(
                ExpensePolicyEvaluation.tenant_id == scope.tenant_id,
                ExpensePolicyEvaluation.batch_id == claim.evaluation_batch_id,
                ExpensePolicyEvaluation.result == EvaluationResult.BLOCKED,
            )
        )
        if blocked:
            reasons.append("policy.blocked")
    return ReimbursementEligibility(
        claim_id=claim.id,
        eligible=not reasons,
        reasons=tuple(reasons),
        approved_amount=approved,
        currency_code=claim.currency_code,
        decision_reference=claim.decision_reference,
        evaluation_batch_id=claim.evaluation_batch_id,
    )


__all__ = [
    "add_policy_rule",
    "attach_receipt",
    "attach_stored_receipt",
    "cancel_claim",
    "create_category",
    "create_claim",
    "create_policy_revision",
    "publish_policy",
    "record_receipt_verification",
    "reimbursement_eligibility",
    "revise_claim",
    "resubmit_claim",
    "retire_policy",
    "withdraw_claim_approval",
]
