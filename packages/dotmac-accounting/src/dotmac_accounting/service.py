"""The tenant accounting decision engine in the caller's transaction.

Every query carries tenant scope even though PostgreSQL RLS enforces it again.
Services add/mutate/flush only: they never construct a session, commit or roll
back. Kernel idempotency owns replay; immutable ledger/period evidence is the
domain result, not a competing replay mechanism.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from uuid import UUID

from dotmac_kernel.audit_record import acting
from dotmac_kernel.booking import card_ledger_accounts, unrevalued_accounts
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.display import company_day
from dotmac_kernel.idempotency import execute_once, fingerprint_of
from dotmac_kernel.models import Tenant
from dotmac_kernel.money import Money, currency
from dotmac_kernel.setting_scopes import SettingScope
from dotmac_kernel.settings_resolver import resolve_strict
from dotmac_kernel.transactions import conflict_savepoint
from sqlalchemy import Select, and_, exists, func, or_, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, aliased

from dotmac_accounting.contracts import (
    AccountChangeKind,
    AccountKind,
    ActivateAccount,
    Conflict,
    CreateAccount,
    CreateAccountCategory,
    CreateDimension,
    CreateDimensionValue,
    CreateFiscalPeriod,
    CreateFiscalYear,
    CreateJournal,
    InvalidAccount,
    InvalidDimension,
    InvalidJournal,
    InvalidPeriod,
    InvalidTransition,
    JournalKind,
    JournalLineInput,
    JournalStatus,
    NotFound,
    OpenItem,
    PeriodCloseEvidence,
    PeriodHasOpenItems,
    PeriodStatus,
    RecodeAccount,
    RetireAccount,
    ReverseJournal,
    UpdateAccountFlags,
    VoidDraftJournal,
)
from dotmac_accounting.models import (
    Account,
    AccountCategory,
    AccountChange,
    AccountingDimension,
    AccountingDimensionValue,
    FiscalPeriod,
    FiscalYear,
    JournalEntry,
    JournalLine,
    JournalLineDimension,
    PeriodEvent,
    PostedLedgerDimension,
    PostedLedgerLine,
    PostingIntakeRow,
    RefusedBooking,
)
from dotmac_accounting.module_accounts import hand_refusal
from dotmac_accounting.posting_settings import (
    CLOSE_WITH_OPEN_ITEMS,
    JOURNAL_SECOND_PERSON,
    MONTH_CLOSE_APPROVAL,
    MONTH_OPEN_DAYS_BEFORE,
    MONTH_OPENS_BY_ITSELF,
    VOID_SECOND_PERSON,
)

MONEY_QUANTUM = Decimal("0.000001")
#: The source versions of the entry a document booked through the ledger port:
#: "book:1", and the next where a total was taken out after a restore.
BOOKED_LIKE = "book:%"
#: The source kinds of an entry a person made: it is its own document.
HAND_KINDS = frozenset({"journal", "manual_journal"})
#: Made but not in the books: seen among the unbooked, and keeps its month open.
UNBOOKED = (JournalStatus.DRAFT, JournalStatus.SUBMITTED, JournalStatus.APPROVED)


def _money(value: Decimal) -> Decimal:
    return value.quantize(MONEY_QUANTUM, rounding=ROUND_HALF_UP)


def _required(value: str, label: str, maximum: int) -> str:
    normalized = value.strip()
    if not normalized:
        raise ValueError(f"{label} is required")
    if len(normalized) > maximum:
        raise ValueError(f"{label} must be at most {maximum} characters")
    return normalized


def _code(value: str, label: str, maximum: int) -> str:
    return _required(value, label, maximum).upper()


def _currency(value: str | None) -> str | None:
    if value is None:
        return None
    result = _code(value, "currency code", 3)
    if len(result) != 3:
        raise InvalidAccount("currency code must contain exactly three characters")
    return result


TENANT_CONFIG_LOCK_NAMESPACE = "dotmac_accounting.tenant_config.v1"


def _tenant_lock(db: Session, tenant_id: UUID, *, shared: bool = False) -> None:
    """Serialise tenant-level configuration against intake delivery.

    A transaction-scoped PostgreSQL advisory lock on a module-namespaced key,
    never a row lock on ``public.tenants``: the kernel grants ``app_user`` only
    SELECT there, and every row-locking clause (FOR UPDATE and FOR SHARE alike)
    needs UPDATE privilege, so a row lock cannot run from a tenant route. Every
    other Starter module serialises per tenant the same way.

    * exclusive (default): configuration commands (enable, frozen settings, the
      timing baseline, rules, ``create_fiscal_year``). It waits for in-flight
      deliveries and blocks new ones until it commits.
    * ``shared=True``: ``receive``. Deliveries never block each other.

    It is taken first by both sides, so it adds no deadlock cycle; it is released
    at commit or rollback (safe with pooled connections) and is a no-op off
    PostgreSQL. The existence check is a plain SELECT (``app_user`` has SELECT).
    """
    if db.scalar(select(Tenant.id).where(Tenant.id == tenant_id)) is None:
        raise NotFound("tenant was not found")
    bind = db.get_bind()
    if bind.dialect.name != "postgresql":
        return
    function = "pg_advisory_xact_lock_shared" if shared else "pg_advisory_xact_lock"
    db.execute(
        text(f"SELECT {function}(hashtextextended(:key, 0))"),  # nosec B608
        {"key": f"{TENANT_CONFIG_LOCK_NAMESPACE}:{tenant_id}"},
    )


def _flush_unique(db: Session, row: object, *, label: str) -> None:
    # Public engine-free kernel module: ``dotmac_kernel.db`` builds the reference
    # runtime engine on import and fails in a composed app.
    try:
        with conflict_savepoint(db):
            db.add(row)
            db.flush()
    except IntegrityError as exc:
        raise Conflict(f"{label} already exists") from exc


def _category(db: Session, tenant_id: UUID, category_id: UUID) -> AccountCategory:
    row = db.scalar(
        select(AccountCategory).where(
            AccountCategory.tenant_id == tenant_id, AccountCategory.id == category_id
        )
    )
    if row is None:
        raise NotFound("account category was not found")
    return row


def _account(
    db: Session, tenant_id: UUID, account_id: UUID, *, lock: bool = False
) -> Account:
    stmt = select(Account).where(
        Account.tenant_id == tenant_id, Account.id == account_id
    )
    if lock:
        stmt = stmt.with_for_update()
    row = db.scalar(stmt)
    if row is None:
        raise NotFound("account was not found")
    return row


def _year(
    db: Session, tenant_id: UUID, year_id: UUID, *, lock: bool = False
) -> FiscalYear:
    stmt = select(FiscalYear).where(
        FiscalYear.tenant_id == tenant_id, FiscalYear.id == year_id
    )
    if lock:
        stmt = stmt.with_for_update()
    row = db.scalar(stmt)
    if row is None:
        raise NotFound("fiscal year was not found")
    return row


def _period(
    db: Session, tenant_id: UUID, period_id: UUID, *, lock: bool = False
) -> FiscalPeriod:
    stmt = select(FiscalPeriod).where(
        FiscalPeriod.tenant_id == tenant_id, FiscalPeriod.id == period_id
    )
    if lock:
        stmt = stmt.with_for_update()
    row = db.scalar(stmt)
    if row is None:
        raise NotFound("fiscal period was not found")
    return row


def _period_for_date(
    db: Session, tenant_id: UUID, posting_date: date, *, lock: bool = False
) -> FiscalPeriod:
    stmt = select(FiscalPeriod).where(
        FiscalPeriod.tenant_id == tenant_id,
        FiscalPeriod.start_date <= posting_date,
        FiscalPeriod.end_date >= posting_date,
    )
    if lock:
        stmt = stmt.with_for_update()
    rows = list(db.scalars(stmt))
    if not rows:
        raise InvalidPeriod("no fiscal period contains the posting date")
    if len(rows) != 1:
        raise InvalidPeriod("more than one fiscal period contains the posting date")
    return rows[0]


def _journal(
    db: Session, tenant_id: UUID, journal_id: UUID, *, lock: bool = False
) -> JournalEntry:
    stmt = select(JournalEntry).where(
        JournalEntry.tenant_id == tenant_id, JournalEntry.id == journal_id
    )
    if lock:
        stmt = stmt.with_for_update()
    row = db.scalar(stmt)
    if row is None:
        raise NotFound("journal was not found")
    return row


def create_account_category(
    db: Session, *, scope: TenantScope, command: CreateAccountCategory
) -> AccountCategory:
    tenant_id = scope.tenant_id
    code = _code(command.code, "category code", 30)
    name = _required(command.name, "category name", 160)
    if command.parent_id is not None:
        parent = _category(db, tenant_id, command.parent_id)
        if parent.account_class != command.account_class:
            raise InvalidAccount(
                "a child category must share its parent's account class"
            )
    row = AccountCategory(
        tenant_id=tenant_id,
        code=code,
        name=name,
        account_class=command.account_class,
        description=command.description,
        parent_id=command.parent_id,
    )
    _flush_unique(db, row, label="account category code")
    return row


def create_account(
    db: Session, *, scope: TenantScope, command: CreateAccount
) -> Account:
    tenant_id = scope.tenant_id
    category = _category(db, tenant_id, command.category_id)
    if not category.is_active:
        raise InvalidAccount("account category is inactive")
    if command.parent_id is not None:
        parent = _account(db, tenant_id, command.parent_id)
        if parent.kind == AccountKind.POSTING:
            raise InvalidAccount("a posting account cannot be a parent account")
    posting_allowed = command.posting_allowed
    if command.kind != AccountKind.POSTING and posting_allowed:
        raise InvalidAccount("only a posting account can allow journal posting")
    row = Account(
        tenant_id=tenant_id,
        category_id=category.id,
        parent_id=command.parent_id,
        code=_code(command.code, "account code", 40),
        name=_required(command.name, "account name", 200),
        description=command.description,
        kind=command.kind,
        normal_balance=command.normal_balance,
        currency_code=_currency(command.currency_code),
        posting_allowed=posting_allowed,
        is_cash=command.is_cash,
    )
    _flush_unique(db, row, label="account code")
    return row


def mark_cash_account(
    db: Session, *, scope: TenantScope, account_id: UUID, is_cash: bool
) -> Account:
    """Say whether an account counts as cash. No figure changes; the change is
    in the record's history."""
    account = _account(db, scope.tenant_id, account_id, lock=True)
    if is_cash:
        refuse_card_as_cash(db, scope.tenant_id, account_id)
    account.is_cash = is_cash
    db.flush()
    return account


def refuse_card_as_cash(db: Session, tenant_id: UUID, account_id: UUID) -> None:
    """What a company card owes is not money we have; nor is what waits to be
    explained."""
    if str(account_id) in card_ledger_accounts(db, tenant_id).values():
        raise InvalidAccount("A card account books here: it does not count as cash.")
    if str(account_id) in unrevalued_accounts(db, tenant_id):
        raise InvalidAccount(
            "Card spending waits on this account to be explained: it does not "
            "count as cash."
        )


def create_fiscal_year(
    db: Session, *, scope: TenantScope, command: CreateFiscalYear
) -> FiscalYear:
    if command.start_date > command.end_date:
        raise InvalidPeriod("fiscal year start date must not follow its end date")
    tenant_id = scope.tenant_id
    _tenant_lock(db, tenant_id)
    overlap = db.scalar(
        select(FiscalYear.id)
        .where(
            FiscalYear.tenant_id == tenant_id,
            FiscalYear.start_date <= command.end_date,
            FiscalYear.end_date >= command.start_date,
        )
        .limit(1)
    )
    if overlap is not None:
        raise InvalidPeriod("fiscal years cannot overlap")
    row = FiscalYear(
        tenant_id=tenant_id,
        code=_code(command.code, "fiscal year code", 20),
        name=_required(command.name, "fiscal year name", 80),
        start_date=command.start_date,
        end_date=command.end_date,
    )
    _flush_unique(db, row, label="fiscal year")
    return row


def create_fiscal_period(
    db: Session, *, scope: TenantScope, command: CreateFiscalPeriod
) -> FiscalPeriod:
    if command.period_number <= 0:
        raise InvalidPeriod("period number must be positive")
    if command.start_date > command.end_date:
        raise InvalidPeriod("period start date must not follow its end date")
    tenant_id = scope.tenant_id
    year = _year(db, tenant_id, command.fiscal_year_id, lock=True)
    if command.start_date < year.start_date or command.end_date > year.end_date:
        raise InvalidPeriod("a fiscal period must be contained by its fiscal year")
    overlap = db.scalar(
        select(FiscalPeriod.id)
        .where(
            FiscalPeriod.tenant_id == tenant_id,
            FiscalPeriod.fiscal_year_id == year.id,
            FiscalPeriod.start_date <= command.end_date,
            FiscalPeriod.end_date >= command.start_date,
        )
        .limit(1)
    )
    if overlap is not None:
        raise InvalidPeriod("fiscal periods cannot overlap")
    row = FiscalPeriod(
        tenant_id=tenant_id,
        fiscal_year_id=year.id,
        period_number=command.period_number,
        name=_required(command.name, "period name", 80),
        start_date=command.start_date,
        end_date=command.end_date,
        is_adjustment=command.is_adjustment,
        status=PeriodStatus.FUTURE,
    )
    _flush_unique(db, row, label="fiscal period")
    return row


def create_dimension(
    db: Session, *, scope: TenantScope, command: CreateDimension
) -> AccountingDimension:
    row = AccountingDimension(
        tenant_id=scope.tenant_id,
        code=_code(command.code, "dimension code", 40),
        name=_required(command.name, "dimension name", 160),
        description=command.description,
    )
    _flush_unique(db, row, label="accounting dimension code")
    return row


def create_dimension_value(
    db: Session, *, scope: TenantScope, command: CreateDimensionValue
) -> AccountingDimensionValue:
    tenant_id = scope.tenant_id
    dimension = db.scalar(
        select(AccountingDimension).where(
            AccountingDimension.tenant_id == tenant_id,
            AccountingDimension.id == command.dimension_id,
        )
    )
    if dimension is None:
        raise NotFound("accounting dimension was not found")
    if not dimension.is_active:
        raise InvalidDimension("accounting dimension is inactive")
    if command.parent_id is not None:
        parent = db.scalar(
            select(AccountingDimensionValue).where(
                AccountingDimensionValue.tenant_id == tenant_id,
                AccountingDimensionValue.id == command.parent_id,
            )
        )
        if parent is None or parent.dimension_id != dimension.id:
            raise InvalidDimension(
                "dimension value parent belongs to another dimension"
            )
    row = AccountingDimensionValue(
        tenant_id=tenant_id,
        dimension_id=dimension.id,
        parent_id=command.parent_id,
        code=_code(command.code, "dimension value code", 80),
        name=_required(command.name, "dimension value name", 200),
    )
    _flush_unique(db, row, label="dimension value code")
    return row


def _event(
    db: Session,
    *,
    tenant_id: UUID,
    period: FiscalPeriod,
    kind: str,
    before: PeriodStatus,
    after: PeriodStatus,
    actor_ref: str,
    approval_reference: str | None,
    evidence: dict[str, object],
    occurred_at: datetime,
) -> None:
    db.add(
        PeriodEvent(
            tenant_id=tenant_id,
            period_id=period.id,
            event_kind=kind,
            from_status=before.value,
            to_status=after.value,
            actor_ref=_required(actor_ref, "actor reference", 255),
            approval_reference=approval_reference,
            evidence=evidence,
            occurred_at=occurred_at,
        )
    )
    db.flush()


def open_period(
    db: Session,
    *,
    scope: TenantScope,
    period_id: UUID,
    actor_ref: str,
    occurred_at: datetime,
) -> FiscalPeriod:
    period = _period(db, scope.tenant_id, period_id, lock=True)
    if period.status != PeriodStatus.FUTURE:
        raise InvalidPeriod("only a future period can be opened")
    before = period.status
    with _moving(db, "open", FiscalPeriod):
        period.status = PeriodStatus.OPEN
    _event(
        db,
        tenant_id=scope.tenant_id,
        period=period,
        kind="open",
        before=before,
        after=period.status,
        actor_ref=actor_ref,
        approval_reference=None,
        evidence={},
        occurred_at=occurred_at,
    )
    return period


def open_intake_rows(tenant_id: UUID) -> Select[tuple[PostingIntakeRow]]:
    """Consequences received and not in the books. A refusal that another version
    of the same document has since settled is no longer open."""
    settled = aliased(PostingIntakeRow)
    return select(PostingIntakeRow).where(
        PostingIntakeRow.tenant_id == tenant_id,
        or_(
            PostingIntakeRow.state.in_(("received", "waiting")),
            and_(
                PostingIntakeRow.state == "refused",
                ~exists().where(
                    settled.tenant_id == tenant_id,
                    settled.owner == PostingIntakeRow.owner,
                    settled.document_kind == PostingIntakeRow.document_kind,
                    settled.document_id == PostingIntakeRow.document_id,
                    settled.state.in_(("posted", "no_posting")),
                ),
            ),
        ),
    )


def open_refusals(tenant_id: UUID) -> Select[tuple[RefusedBooking]]:
    """Bookings refused to another module and still owed."""
    return select(RefusedBooking).where(
        RefusedBooking.tenant_id == tenant_id, RefusedBooking.settled_at.is_(None)
    )


def open_items(
    db: Session, scope: TenantScope, period: FiscalPeriod
) -> tuple[OpenItem, ...]:
    """What still waits or was refused in this month."""
    out = [
        OpenItem(
            journal.number,
            journal.posting_date,
            journal.status.value,
            journal.description,
        )
        for journal in db.scalars(
            select(JournalEntry).where(
                JournalEntry.tenant_id == scope.tenant_id,
                JournalEntry.fiscal_period_id == period.id,
                JournalEntry.status.in_(UNBOOKED),
            )
        )
    ]
    out += [
        OpenItem(
            f"{row.owner} {row.document_kind} {row.document_id}",
            row.day,
            "refused",
            row.reason,
        )
        for row in db.scalars(
            open_refusals(scope.tenant_id).where(
                RefusedBooking.day >= period.start_date,
                RefusedBooking.day <= period.end_date,
            )
        )
    ]
    out += [
        OpenItem(
            f"{row.owner} {row.document_kind} {row.document_id}",
            row.business_date,
            row.state,
            row.waiting_reason or row.refusal_reason or "",
        )
        for row in db.scalars(
            open_intake_rows(scope.tenant_id).where(
                PostingIntakeRow.business_date >= period.start_date,
                PostingIntakeRow.business_date <= period.end_date,
            )
        )
    ]
    return tuple(sorted(out, key=lambda item: (item.on, item.what)))


def moved_in(db: Session, scope: TenantScope, period: FiscalPeriod) -> list[dict]:
    """What is booked in this month and dated before it, for the closing list."""
    return [
        {"what": row.number, "on": row.entry_date.isoformat(), "about": row.reference}
        for row in db.scalars(
            select(JournalEntry)
            .where(
                JournalEntry.tenant_id == scope.tenant_id,
                JournalEntry.fiscal_period_id == period.id,
                JournalEntry.entry_date < period.start_date,
            )
            .order_by(JournalEntry.entry_date, JournalEntry.number)
        )
    ]


def _may_leave_open(
    db: Session, scope: TenantScope, period: FiscalPeriod
) -> tuple[bool, list[dict[str, str]]]:
    """Refuses a month with open items unless the setting allows it; returns
    what is left open, for the record of who closed it."""
    items = open_items(db, scope, period)
    if not items:
        return False, []
    allowed = bool(
        resolve_strict(
            db, CLOSE_WITH_OPEN_ITEMS, scope=SettingScope.tenant(scope.tenant_id)
        )
    )
    if not allowed:
        raise PeriodHasOpenItems(items)
    return allowed, [
        {"what": i.what, "on": i.on.isoformat(), "state": i.state, "why": i.why}
        for i in items
    ]


def due_months(db: Session, scope: TenantScope, *, on: date) -> list[UUID]:
    """The months whose time has come: still in the future and not over, never a
    closed one, and no extra month for corrections."""
    tenant = SettingScope.tenant(scope.tenant_id)
    if not resolve_strict(db, MONTH_OPENS_BY_ITSELF, scope=tenant):
        return []
    days = int(resolve_strict(db, MONTH_OPEN_DAYS_BEFORE, scope=tenant))
    return list(
        db.scalars(
            select(FiscalPeriod.id)
            .where(
                FiscalPeriod.tenant_id == scope.tenant_id,
                FiscalPeriod.status == PeriodStatus.FUTURE,
                FiscalPeriod.is_adjustment.is_(False),
                FiscalPeriod.start_date <= on + timedelta(days=days),
                FiscalPeriod.end_date >= on,
            )
            .order_by(FiscalPeriod.start_date)
        )
    )


def _open_if_due(
    db: Session, scope: TenantScope, period: FiscalPeriod, at: datetime
) -> None:
    """The first booking opens its month, where the job has not yet. The other
    due months are the job's."""
    if period.status == PeriodStatus.FUTURE and period.id in due_months(
        db, scope, on=company_day(db, scope.tenant_id, at)
    ):
        open_period(
            db,
            scope=scope,
            period_id=period.id,
            actor_ref="system:months",
            occurred_at=at,
        )


def reopening_of(db: Session, period: FiscalPeriod) -> PeriodEvent | None:
    """The reopening a reopened month stands in: when, and by whom."""
    if period.status != PeriodStatus.REOPENED:
        return None
    return db.scalar(
        select(PeriodEvent)
        .where(
            PeriodEvent.tenant_id == period.tenant_id,
            PeriodEvent.period_id == period.id,
            PeriodEvent.event_kind == "reopen",
        )
        .order_by(PeriodEvent.occurred_at.desc())
        .limit(1)
    )


def _require_balanced(db: Session, tenant_id: UUID, period: FiscalPeriod) -> None:
    """No setting closes a month whose two sides differ."""
    debit, credit = db.execute(
        select(
            func.coalesce(func.sum(PostedLedgerLine.debit), 0),
            func.coalesce(func.sum(PostedLedgerLine.credit), 0),
        ).where(
            PostedLedgerLine.tenant_id == tenant_id,
            PostedLedgerLine.fiscal_period_id == period.id,
        )
    ).one()
    if _money(Decimal(debit) - Decimal(credit)) != 0:
        raise InvalidPeriod("the two sides of this month's ledger differ")


def note_asked(
    db: Session,
    *,
    scope: TenantScope,
    period_id: UUID,
    act: str,
    approval_reference: str,
    reason: str,
    actor_ref: str,
    occurred_at: datetime,
) -> None:
    """That an approval to ``act`` on the month was asked, kept with it."""
    period = _period(db, scope.tenant_id, period_id, lock=True)
    _event(
        db,
        tenant_id=scope.tenant_id,
        period=period,
        kind=f"ask_{act}",
        before=period.status,
        after=period.status,
        actor_ref=actor_ref,
        approval_reference=approval_reference,
        evidence={"reason": reason[:2000]},
        occurred_at=occurred_at,
    )


def _period_approval(
    db: Session, scope: TenantScope, approval_reference: str | None
) -> str | None:
    """One person with the right closes, reopens or locks a month; an approval
    reference is asked only where the setting says so."""
    given = str(approval_reference or "").strip()
    if given:
        return _required(given, "approval reference", 255)
    if resolve_strict(
        db, MONTH_CLOSE_APPROVAL, scope=SettingScope.tenant(scope.tenant_id)
    ):
        raise InvalidPeriod("this company asks for an approval reference here")
    return None


def soft_close_period(
    db: Session,
    *,
    scope: TenantScope,
    period_id: UUID,
    evidence: PeriodCloseEvidence,
    actor_ref: str,
    approval_reference: str | None = None,
    open_reason: str = "",
    occurred_at: datetime,
) -> FiscalPeriod:
    period = _period(db, scope.tenant_id, period_id, lock=True)
    if period.status not in {PeriodStatus.OPEN, PeriodStatus.REOPENED}:
        raise InvalidPeriod("only an open or reopened period can be soft-closed")
    approval = _period_approval(db, scope, approval_reference)
    payload = evidence.payload()
    _require_balanced(db, scope.tenant_id, period)
    _, left_open = _may_leave_open(db, scope, period)
    if left_open:
        payload = {**payload, "left_open": left_open}
    if moved := moved_in(db, scope, period):
        payload = {**payload, "moved_in": moved}
    if open_reason:
        payload = {**payload, "closed_with_open": open_reason[:2000]}
    before = period.status
    with _moving(db, "close", FiscalPeriod):
        period.status = PeriodStatus.SOFT_CLOSED
        period.reopen_token = None
    _event(
        db,
        tenant_id=scope.tenant_id,
        period=period,
        kind="soft_close",
        before=before,
        after=period.status,
        actor_ref=actor_ref,
        approval_reference=approval,
        evidence=payload,
        occurred_at=occurred_at,
    )
    return period


def reopen_period(
    db: Session,
    *,
    scope: TenantScope,
    period_id: UUID,
    actor_ref: str,
    approval_reference: str | None = None,
    reason: str,
    occurred_at: datetime,
) -> FiscalPeriod:
    period = _period(db, scope.tenant_id, period_id, lock=True)
    if period.status == PeriodStatus.LOCKED:
        raise InvalidPeriod("a locked period can never be reopened")
    if period.status != PeriodStatus.SOFT_CLOSED:
        raise InvalidPeriod("only a soft-closed period can be reopened")
    approval = _period_approval(db, scope, approval_reference)
    reason_value = _required(reason, "reopen reason", 2000)
    before = period.status
    with _moving(db, "reopen", FiscalPeriod):
        period.status = PeriodStatus.REOPENED
        period.reopen_token = uuid.uuid4()
    _event(
        db,
        tenant_id=scope.tenant_id,
        period=period,
        kind="reopen",
        before=before,
        after=period.status,
        actor_ref=actor_ref,
        approval_reference=approval,
        evidence={"reason": reason_value, "reopen_token": str(period.reopen_token)},
        occurred_at=occurred_at,
    )
    return period


def lock_period(
    db: Session,
    *,
    scope: TenantScope,
    period_id: UUID,
    actor_ref: str,
    approval_reference: str | None = None,
    open_reason: str = "",
    occurred_at: datetime,
) -> FiscalPeriod:
    period = _period(db, scope.tenant_id, period_id, lock=True)
    if period.status != PeriodStatus.SOFT_CLOSED:
        raise InvalidPeriod("only a soft-closed period can be locked")
    approval = _period_approval(db, scope, approval_reference)
    _, left_open = _may_leave_open(db, scope, period)
    before = period.status
    with _moving(db, "lock", FiscalPeriod):
        period.status = PeriodStatus.LOCKED
    _event(
        db,
        tenant_id=scope.tenant_id,
        period=period,
        kind="lock",
        before=before,
        after=period.status,
        actor_ref=actor_ref,
        approval_reference=approval,
        evidence={
            **({"left_open": left_open} if left_open else {}),
            **({"closed_with_open": open_reason[:2000]} if open_reason else {}),
        },
        occurred_at=occurred_at,
    )
    return period


def _functional(
    lines: tuple[JournalLineInput, ...], rate: Decimal, home: str | None = None
) -> list[tuple[Decimal, Decimal]]:
    """``(debit, credit)`` of each line in the company currency.

    Each is amount times rate to six places, or for a journal by hand to the places
    that currency, ``home``, has. What rounding leaves between the two sides goes on
    the largest line of the smaller side; an entry that does not balance in its own
    currency is left as it is, and refused.
    """

    def worked_out(amount: Decimal) -> Decimal:
        if home is None:
            return _money(amount * rate)
        return Money.of(amount * rate, currency(home)).amount

    amounts = [(_money(line.debit), _money(line.credit)) for line in lines]
    out = [(worked_out(d), worked_out(c)) for d, c in amounts]
    if sum(d for d, _ in amounts) != sum(c for _, c in amounts) or not out:
        return out
    gap = sum((d - c for d, c in out), Decimal("0"))
    if gap:
        side = 1 if gap > 0 else 0
        at = max(range(len(out)), key=lambda i: out[i][side])
        pair = list(out[at])
        pair[side] += abs(gap)
        out[at] = (pair[0], pair[1])
    return out


def _validated_lines(
    db: Session,
    *,
    tenant_id: UUID,
    command: CreateJournal,
    currency_code: str,
) -> tuple[
    list[tuple[JournalLineInput, Account, list[AccountingDimensionValue]]],
    Decimal,
    Decimal,
    Decimal,
    Decimal,
]:
    if len(command.lines) < 2:
        raise InvalidJournal("a journal must contain at least two lines")
    if command.exchange_rate <= 0:
        raise InvalidJournal("exchange rate must be greater than zero")
    total_debit = Decimal("0")
    total_credit = Decimal("0")
    total_debit_functional = Decimal("0")
    total_credit_functional = Decimal("0")
    resolved: list[
        tuple[JournalLineInput, Account, list[AccountingDimensionValue]]
    ] = []
    for line, (debit_functional, credit_functional) in zip(
        command.lines, _functional(command.lines, command.exchange_rate), strict=True
    ):
        line.validate()
        account = _account(db, tenant_id, line.account_id)
        if (
            not account.is_active
            or not account.posting_allowed
            or account.kind != AccountKind.POSTING
        ):
            raise InvalidAccount(
                f"account {account.code} is not open for posting"
                + ("" if account.is_active else ": activate the account first")
            )
        if account.currency_code is not None and account.currency_code != currency_code:
            raise InvalidAccount(
                f"account {account.code} accepts only {account.currency_code} journals"
            )
        values: list[AccountingDimensionValue] = []
        dimension_ids: set[UUID] = set()
        for value_id in line.dimension_value_ids:
            value = db.scalar(
                select(AccountingDimensionValue).where(
                    AccountingDimensionValue.tenant_id == tenant_id,
                    AccountingDimensionValue.id == value_id,
                )
            )
            if value is None or not value.is_active:
                raise InvalidDimension("dimension value was not found or is inactive")
            dimension = db.scalar(
                select(AccountingDimension).where(
                    AccountingDimension.tenant_id == tenant_id,
                    AccountingDimension.id == value.dimension_id,
                )
            )
            if dimension is None or not dimension.is_active:
                raise InvalidDimension("accounting dimension is inactive")
            if value.dimension_id in dimension_ids:
                raise InvalidDimension(
                    "a journal line may select one value per dimension"
                )
            dimension_ids.add(value.dimension_id)
            values.append(value)
        debit, credit = _money(line.debit), _money(line.credit)
        total_debit += debit
        total_credit += credit
        total_debit_functional += debit_functional
        total_credit_functional += credit_functional
        resolved.append((line, account, values))
    if total_debit <= 0 or total_debit != total_credit:
        raise InvalidJournal(
            "journal debit and credit totals must balance and be positive"
        )
    if total_debit_functional != total_credit_functional:
        raise InvalidJournal("journal functional debit and credit totals must balance")
    return (
        resolved,
        _money(total_debit),
        _money(total_credit),
        _money(total_debit_functional),
        _money(total_credit_functional),
    )


def create_journal(
    db: Session,
    *,
    scope: TenantScope,
    command: CreateJournal,
    idempotency_key: str,
    idempotency_expires_at: datetime | None,
    recorded_at: datetime,
) -> JournalEntry:
    tenant_id = scope.tenant_id
    payload = command.fingerprint_payload()
    request_fingerprint = fingerprint_of(payload)
    source = command.source.normalized()

    if command.kind == JournalKind.REVERSAL:
        raise InvalidJournal("a reversal is made by reversing its original")

    def operation(session: Session) -> Mapping[str, object]:
        existing = session.scalar(
            select(JournalEntry).where(
                JournalEntry.tenant_id == tenant_id,
                JournalEntry.source_owner == source.owner,
                JournalEntry.source_document_kind == source.document_kind,
                JournalEntry.source_document_id == source.document_id,
                JournalEntry.source_version == source.version,
            )
        )
        if existing is not None:
            if existing.request_fingerprint != request_fingerprint:
                raise Conflict(
                    "source identity already names a different journal request"
                )
            return {"journal_id": str(existing.id)}
        period = _period_for_date(session, tenant_id, command.posting_date)
        (
            resolved,
            total_debit,
            total_credit,
            functional_debit,
            functional_credit,
        ) = _validated_lines(
            session,
            tenant_id=tenant_id,
            command=command,
            currency_code=str(payload["currency_code"]),
        )
        journal = JournalEntry(
            tenant_id=tenant_id,
            fiscal_period_id=period.id,
            number=str(payload["number"]),
            kind=command.kind,
            status=JournalStatus.DRAFT,
            entry_date=command.entry_date,
            posting_date=command.posting_date,
            description=str(payload["description"]),
            reference=str(payload["reference"])
            if payload["reference"] is not None
            else None,
            currency_code=str(payload["currency_code"]),
            exchange_rate=command.exchange_rate,
            total_debit=total_debit,
            total_credit=total_credit,
            total_debit_functional=functional_debit,
            total_credit_functional=functional_credit,
            source_owner=source.owner,
            source_document_kind=source.document_kind,
            source_document_id=source.document_id,
            source_version=source.version,
            source_fingerprint=source.fingerprint,
            request_fingerprint=request_fingerprint,
            made_by=command.made_by,
            created_at=recorded_at,
            updated_at=recorded_at,
        )
        session.add(journal)
        session.flush()
        functional = _functional(command.lines, command.exchange_rate)
        for number, (line, _account_row, values) in enumerate(resolved, start=1):
            row = JournalLine(
                tenant_id=tenant_id,
                journal_id=journal.id,
                line_number=number,
                account_id=line.account_id,
                description=line.description,
                debit=_money(line.debit),
                credit=_money(line.credit),
                debit_functional=functional[number - 1][0],
                credit_functional=functional[number - 1][1],
                created_at=recorded_at,
                updated_at=recorded_at,
            )
            session.add(row)
            session.flush()
            for value in values:
                session.add(
                    JournalLineDimension(
                        tenant_id=tenant_id,
                        journal_line_id=row.id,
                        dimension_id=value.dimension_id,
                        dimension_value_id=value.id,
                        created_at=recorded_at,
                    )
                )
        session.flush()
        return {"journal_id": str(journal.id)}

    outcome = execute_once(
        db,
        tenant_id=tenant_id,
        scope="accounting.create_journal",
        key=idempotency_key,
        operation=operation,
        fingerprint=request_fingerprint,
        expires_at=idempotency_expires_at,
    )
    return _journal(db, tenant_id, UUID(str(outcome.result["journal_id"])))


def _require_postable_period(
    period: FiscalPeriod, *, kind: JournalKind, reopen_token: UUID | None
) -> None:
    if period.status == PeriodStatus.REOPENED:
        if reopen_token is None or reopen_token != period.reopen_token:
            raise InvalidPeriod(
                "posting to a reopened period requires its current reopen token"
            )
    elif period.status != PeriodStatus.OPEN:
        raise InvalidPeriod(
            f"period is {period.status.value.lower()} and rejects posting"
        )
    if period.is_adjustment and kind not in {
        JournalKind.ADJUSTMENT,
        JournalKind.CLOSING,
    }:
        raise InvalidPeriod(
            "an adjustment period accepts adjustment or closing journals only"
        )


def _journal_lines(db: Session, tenant_id: UUID, journal_id: UUID) -> list[JournalLine]:
    return list(
        db.scalars(
            select(JournalLine)
            .where(
                JournalLine.tenant_id == tenant_id, JournalLine.journal_id == journal_id
            )
            .order_by(JournalLine.line_number)
        )
    )


def _require_active_posting_references(
    db: Session, *, tenant_id: UUID, journal: JournalEntry, lines: list[JournalLine]
) -> None:
    for line in lines:
        account = _account(db, tenant_id, line.account_id, lock=True)
        if (
            not account.is_active
            or not account.posting_allowed
            or account.kind != AccountKind.POSTING
        ):
            raise InvalidAccount(
                f"account {account.code} is not open for posting"
                + ("" if account.is_active else ": activate the account first")
            )
        if (
            account.currency_code is not None
            and account.currency_code != journal.currency_code
        ):
            raise InvalidAccount(
                f"account {account.code} accepts only {account.currency_code} journals"
            )
        assignments = list(
            db.scalars(
                select(JournalLineDimension).where(
                    JournalLineDimension.tenant_id == tenant_id,
                    JournalLineDimension.journal_line_id == line.id,
                )
            )
        )
        for assignment in assignments:
            dimension = db.scalar(
                select(AccountingDimension)
                .where(
                    AccountingDimension.tenant_id == tenant_id,
                    AccountingDimension.id == assignment.dimension_id,
                )
                .with_for_update()
            )
            value = db.scalar(
                select(AccountingDimensionValue)
                .where(
                    AccountingDimensionValue.tenant_id == tenant_id,
                    AccountingDimensionValue.id == assignment.dimension_value_id,
                )
                .with_for_update()
            )
            if (
                dimension is None
                or value is None
                or not dimension.is_active
                or not value.is_active
            ):
                raise InvalidDimension(
                    "journal dimension assignment is inactive or incomplete"
                )


def _append_ledger(
    db: Session,
    *,
    tenant_id: UUID,
    journal: JournalEntry,
    posted_by: str,
    posted_at: datetime,
) -> None:
    for line in _journal_lines(db, tenant_id, journal.id):
        account = _account(db, tenant_id, line.account_id)
        ledger = PostedLedgerLine(
            tenant_id=tenant_id,
            journal_id=journal.id,
            journal_line_id=line.id,
            fiscal_period_id=journal.fiscal_period_id,
            account_id=account.id,
            account_code=account.code,
            journal_number=journal.number,
            entry_date=journal.entry_date,
            posting_date=journal.posting_date,
            description=line.description,
            currency_code=journal.currency_code,
            debit=line.debit_functional,
            credit=line.credit_functional,
            original_debit=line.debit,
            original_credit=line.credit,
            exchange_rate=journal.exchange_rate,
            source_owner=journal.source_owner,
            source_document_kind=journal.source_document_kind,
            source_document_id=journal.source_document_id,
            source_version=journal.source_version,
            source_fingerprint=journal.source_fingerprint,
            posted_by=posted_by,
            posted_at=posted_at,
        )
        db.add(ledger)
        db.flush()
        assignments = list(
            db.scalars(
                select(JournalLineDimension).where(
                    JournalLineDimension.tenant_id == tenant_id,
                    JournalLineDimension.journal_line_id == line.id,
                )
            )
        )
        for assignment in assignments:
            dimension = db.scalar(
                select(AccountingDimension).where(
                    AccountingDimension.tenant_id == tenant_id,
                    AccountingDimension.id == assignment.dimension_id,
                )
            )
            value = db.scalar(
                select(AccountingDimensionValue).where(
                    AccountingDimensionValue.tenant_id == tenant_id,
                    AccountingDimensionValue.id == assignment.dimension_value_id,
                )
            )
            if dimension is None or value is None:
                raise InvalidDimension("journal dimension assignment is incomplete")
            db.add(
                PostedLedgerDimension(
                    tenant_id=tenant_id,
                    ledger_line_id=ledger.id,
                    dimension_id=dimension.id,
                    dimension_code=dimension.code,
                    dimension_value_id=value.id,
                    value_code=value.code,
                    recorded_at=posted_at,
                )
            )
    db.flush()


def post_journal(
    db: Session,
    *,
    scope: TenantScope,
    journal_id: UUID,
    approval_reference: str | None = None,
    posted_by: str,
    idempotency_key: str,
    idempotency_expires_at: datetime | None,
    posted_at: datetime,
    reopen_token: UUID | None = None,
) -> JournalEntry:
    tenant_id = scope.tenant_id
    approval = _required(
        approval_reference or f"by:{posted_by}"[:255], "approval reference", 255
    )
    actor = _required(posted_by, "posted by", 255)
    payload = {
        "journal_id": str(journal_id),
        "approval_reference": approval,
        "posted_by": actor,
        "posted_at": posted_at.isoformat(),
        "reopen_token": str(reopen_token) if reopen_token else None,
    }

    def operation(session: Session) -> Mapping[str, object]:
        journal = _journal(session, tenant_id, journal_id, lock=True)
        if journal.status not in (JournalStatus.DRAFT, JournalStatus.APPROVED):
            raise InvalidTransition("only a draft or approved journal can be posted")
        _refuse_void_asked(journal)
        if (
            journal.status == JournalStatus.DRAFT
            and _made_by_hand(session, journal)
            and _second_person(session, tenant_id)
        ):
            raise InvalidTransition("somebody else must approve this journal first")
        period = _period(session, tenant_id, journal.fiscal_period_id, lock=True)
        _open_if_due(session, scope, period, posted_at)
        _require_postable_period(period, kind=journal.kind, reopen_token=reopen_token)
        if not period.start_date <= journal.posting_date <= period.end_date:
            raise InvalidPeriod("journal posting date is outside its fiscal period")
        if _made_by_hand(session, journal):
            _require_hand(session, journal)
        lines = _journal_lines(session, tenant_id, journal.id)
        _require_active_posting_references(
            session, tenant_id=tenant_id, journal=journal, lines=lines
        )
        original_debit = _money(sum((line.debit for line in lines), Decimal("0")))
        original_credit = _money(sum((line.credit for line in lines), Decimal("0")))
        debit = _money(sum((line.debit_functional for line in lines), Decimal("0")))
        credit = _money(sum((line.credit_functional for line in lines), Decimal("0")))
        if (
            original_debit <= 0
            or original_debit != original_credit
            or original_debit != journal.total_debit
            or original_credit != journal.total_credit
            or debit <= 0
            or debit != credit
            or debit != journal.total_debit_functional
            or credit != journal.total_credit_functional
        ):
            raise InvalidJournal("persisted journal lines are not balanced")
        _append_ledger(
            session,
            tenant_id=tenant_id,
            journal=journal,
            posted_by=actor,
            posted_at=posted_at,
        )
        with _moving(session, "post"):
            journal.status = JournalStatus.POSTED
            journal.approval_reference = approval
            journal.posted_by = actor
            journal.posted_at = posted_at
            journal.updated_at = posted_at
            session.flush()
        return {"journal_id": str(journal.id)}

    outcome = execute_once(
        db,
        tenant_id=tenant_id,
        scope="accounting.post_journal",
        key=idempotency_key,
        operation=operation,
        fingerprint=fingerprint_of(payload),
        expires_at=idempotency_expires_at,
    )
    return _journal(db, tenant_id, UUID(str(outcome.result["journal_id"])))


def _made_by_hand(db: Session, journal: JournalEntry) -> bool:
    """Not booked for a document: neither through the ledger port nor the intake."""
    if (
        journal.source_document_kind not in HAND_KINDS
        or journal.source_version.startswith("book:")
    ):
        return False
    return (
        db.scalar(
            select(PostingIntakeRow.id)
            .where(
                PostingIntakeRow.tenant_id == journal.tenant_id,
                PostingIntakeRow.journal_id == journal.id,
            )
            .limit(1)
        )
        is None
    )


def _second_person(db: Session, tenant_id: UUID) -> bool:
    return bool(
        resolve_strict(db, JOURNAL_SECOND_PERSON, scope=SettingScope.tenant(tenant_id))
    )


def _moving(
    db: Session, code: str, model: type = JournalEntry
) -> AbstractContextManager[None]:
    """A status changes by its declared action, inside a money command
    (`audit_record.acting`); outside one it is refused."""
    # the manifest imports this package's pages, which import this module
    from dotmac_accounting.manifest import module

    return acting(db, module, model, code)


def _sent(
    db: Session,
    tenant_id: UUID,
    journal_id: UUID,
    *,
    from_states: tuple[JournalStatus, ...],
    refusal: str,
) -> JournalEntry:
    journal = _journal(db, tenant_id, journal_id, lock=True)
    if journal.status not in from_states:
        raise InvalidTransition(refusal)
    return journal


def _refuse_void_asked(journal: JournalEntry) -> None:
    if journal.void_asked_by is not None:
        raise InvalidTransition(
            "voiding this journal was asked: keep it or void it first"
        )


def _require_hand(db: Session, journal: JournalEntry) -> None:
    """A journal made by hand balances, and leaves the modules' accounts alone."""
    lines = _journal_lines(db, journal.tenant_id, journal.id)
    debit = sum((line.debit for line in lines), Decimal("0"))
    if len(lines) < 2 or debit <= 0 or debit != sum(line.credit for line in lines):
        raise InvalidJournal("journal debit and credit totals must balance")
    if why := hand_refusal(
        db,
        journal.tenant_id,
        [line.account_id for line in lines],
        journal.reference,
    ):
        raise InvalidJournal(why)


def send_in_journal(
    db: Session, *, scope: TenantScope, journal_id: UUID, at: datetime
) -> JournalEntry:
    """A draft is sent in: it can't be changed until it is sent back."""
    journal = _sent(
        db,
        scope.tenant_id,
        journal_id,
        from_states=(JournalStatus.DRAFT,),
        refusal="only a draft journal can be sent in",
    )
    _refuse_void_asked(journal)
    if _made_by_hand(db, journal):
        _require_hand(db, journal)
    with _moving(db, "send_in"):
        journal.status = JournalStatus.SUBMITTED
        journal.updated_at = at
        db.flush()
    return journal


def approve_journal(
    db: Session,
    *,
    scope: TenantScope,
    journal_id: UUID,
    approved_by: str,
    at: datetime,
) -> JournalEntry:
    """Approved is not booked: it shows among the unbooked until it is posted."""
    journal = _sent(
        db,
        scope.tenant_id,
        journal_id,
        from_states=(JournalStatus.SUBMITTED,),
        refusal="only a journal that was sent in can be approved",
    )
    actor = _required(approved_by, "approved by", 255)
    if _second_person(db, scope.tenant_id) and (
        journal.made_by is None or journal.made_by.casefold() == actor.casefold()
    ):
        raise InvalidTransition("somebody else than its maker must approve a journal")
    with _moving(db, "approve"):
        journal.status = JournalStatus.APPROVED
        journal.approved_by = actor
        journal.approved_at = at
        journal.updated_at = at
        db.flush()
    return journal


def send_back_journal(
    db: Session, *, scope: TenantScope, journal_id: UUID, at: datetime
) -> JournalEntry:
    journal = _sent(
        db,
        scope.tenant_id,
        journal_id,
        from_states=(JournalStatus.SUBMITTED, JournalStatus.APPROVED),
        refusal="only a journal that was sent in can be sent back",
    )
    with _moving(db, "send_back"):
        journal.status = JournalStatus.DRAFT
        journal.approved_by = None
        journal.approved_at = None
        journal.updated_at = at
        db.flush()
    return journal


def reverse_journal(
    db: Session,
    *,
    scope: TenantScope,
    command: ReverseJournal,
    idempotency_key: str,
    idempotency_expires_at: datetime | None,
    reversed_at: datetime,
    from_document: bool = False,
) -> JournalEntry:
    """Add the exact opposite of a posted entry, once.

    ``from_document`` is for the ledger port and the posting intake, which
    reverse for the document itself. An entry a document made is never reversed
    beside it, or the document would stay as if it were booked.
    """
    tenant_id = scope.tenant_id
    payload = command.fingerprint_payload()
    request_fingerprint = fingerprint_of(payload)

    def operation(session: Session) -> Mapping[str, object]:
        original = _journal(session, tenant_id, command.journal_id, lock=True)
        if (
            original.status != JournalStatus.POSTED
            or original.reversal_journal_id is not None
        ):
            raise InvalidTransition("only an unreversed posted journal can be reversed")
        if original.kind == JournalKind.REVERSAL:
            raise InvalidTransition(
                "a reversal is not reversed: make the document again"
            )
        if not (from_document or _made_by_hand(session, original)):
            raise InvalidTransition(
                f"{original.number} belongs to {original.source_owner} "
                f"{original.source_document_kind} {original.source_document_id}: "
                "reverse it there"
            )
        if command.posting_date < original.posting_date:
            raise InvalidPeriod("a reversal cannot be dated before its original")
        period = _period_for_date(session, tenant_id, command.posting_date, lock=True)
        _open_if_due(session, scope, period, reversed_at)
        _require_postable_period(
            period, kind=JournalKind.REVERSAL, reopen_token=command.reopen_token
        )
        reversal = JournalEntry(
            tenant_id=tenant_id,
            fiscal_period_id=period.id,
            number=str(payload["number"]),
            kind=JournalKind.REVERSAL,
            # Lines and dimension assignments are assembled while the journal is
            # draft. The database trigger closes that content only after the
            # evidence append succeeds in this same transaction.
            status=JournalStatus.DRAFT,
            entry_date=command.entry_date or command.posting_date,
            posting_date=command.posting_date,
            description=f"Reversal of {original.number}: {payload['reason']}",
            reference=original.number,
            currency_code=original.currency_code,
            exchange_rate=original.exchange_rate,
            total_debit=original.total_credit,
            total_credit=original.total_debit,
            total_debit_functional=original.total_credit_functional,
            total_credit_functional=original.total_debit_functional,
            source_owner="accounting.reversal",
            source_document_kind="journal",
            source_document_id=str(original.id),
            source_version="1",
            source_fingerprint=request_fingerprint,
            request_fingerprint=request_fingerprint,
            approval_reference=str(payload["approval_reference"]),
            posted_by=str(payload["reversed_by"]),
            posted_at=reversed_at,
            reverses_journal_id=original.id,
            created_at=reversed_at,
            updated_at=reversed_at,
        )
        session.add(reversal)
        session.flush()
        for source_line in _journal_lines(session, tenant_id, original.id):
            line = JournalLine(
                tenant_id=tenant_id,
                journal_id=reversal.id,
                line_number=source_line.line_number,
                account_id=source_line.account_id,
                description=(
                    f"Reversal: {source_line.description or original.description}"
                ),
                debit=source_line.credit,
                credit=source_line.debit,
                debit_functional=source_line.credit_functional,
                credit_functional=source_line.debit_functional,
                created_at=reversed_at,
                updated_at=reversed_at,
            )
            session.add(line)
            session.flush()
            assignments = list(
                session.scalars(
                    select(JournalLineDimension).where(
                        JournalLineDimension.tenant_id == tenant_id,
                        JournalLineDimension.journal_line_id == source_line.id,
                    )
                )
            )
            for assignment in assignments:
                session.add(
                    JournalLineDimension(
                        tenant_id=tenant_id,
                        journal_line_id=line.id,
                        dimension_id=assignment.dimension_id,
                        dimension_value_id=assignment.dimension_value_id,
                        created_at=reversed_at,
                    )
                )
        session.flush()
        _append_ledger(
            session,
            tenant_id=tenant_id,
            journal=reversal,
            posted_by=str(payload["reversed_by"]),
            posted_at=reversed_at,
        )
        with _moving(session, "post"):
            reversal.status = JournalStatus.POSTED
        # The original-row guard verifies that its linked reversal is already
        # posted. Flush that state first; both writes remain in this transaction.
        session.flush()
        with _moving(session, "reverse"):
            original.status = JournalStatus.REVERSED
            original.reversal_journal_id = reversal.id
            original.updated_at = reversed_at
            session.flush()
        return {"journal_id": str(reversal.id)}

    outcome = execute_once(
        db,
        tenant_id=tenant_id,
        scope="accounting.reverse_journal",
        key=idempotency_key,
        operation=operation,
        fingerprint=request_fingerprint,
        expires_at=idempotency_expires_at,
    )
    return _journal(db, tenant_id, UUID(str(outcome.result["journal_id"])))


JOURNAL_VOID_EVENT = "JOURNAL_VOID"


def void_draft_journal(
    db: Session,
    *,
    scope: TenantScope,
    command: VoidDraftJournal,
    idempotency_key: str,
    idempotency_expires_at: datetime | None,
    voided_at: datetime,
) -> JournalEntry:
    """Retire a never-posted DRAFT journal with reason, actors and audit.

    Appends one immutable ``period_events`` row (the journal's period) in the
    same transaction as the status change; the database refuses DRAFT->VOID
    without that row. POSTED, REVERSED and already VOID journals are refused.
    """
    tenant_id = scope.tenant_id
    payload = command.fingerprint_payload()
    request_fingerprint = fingerprint_of(payload)

    def operation(session: Session) -> Mapping[str, object]:
        if (
            str(payload["voided_by"]).casefold()
            == str(payload["approved_by"]).casefold()
        ) and resolve_strict(
            session, VOID_SECOND_PERSON, scope=SettingScope.tenant(tenant_id)
        ):
            raise InvalidTransition("somebody else must approve voiding this journal")
        journal = _journal(session, tenant_id, command.journal_id, lock=True)
        if journal.status != JournalStatus.DRAFT:
            raise InvalidTransition(
                "only a never-posted draft journal can be voided; "
                "a posted journal is corrected by reversal"
            )
        if journal.posted_at is not None or journal.posted_by is not None:
            raise InvalidTransition("a journal with posting evidence cannot be voided")
        period = _period(session, tenant_id, journal.fiscal_period_id, lock=True)
        session.add(
            PeriodEvent(
                tenant_id=tenant_id,
                period_id=period.id,
                event_kind=JOURNAL_VOID_EVENT,
                from_status=JournalStatus.DRAFT.value,
                to_status=JournalStatus.VOID.value,
                actor_ref=str(payload["voided_by"]),
                approval_reference=str(payload["approval_reference"]),
                evidence={
                    "journal_id": str(journal.id),
                    "journal_number": journal.number,
                    "reason": payload["reason"],
                    "approved_by": payload["approved_by"],
                },
                occurred_at=voided_at,
            )
        )
        session.flush()
        with _moving(session, "void"):
            journal.status = JournalStatus.VOID
            journal.updated_at = voided_at
            session.flush()
        return {"journal_id": str(journal.id)}

    outcome = execute_once(
        db,
        tenant_id=tenant_id,
        scope="accounting.void_draft_journal",
        key=idempotency_key,
        operation=operation,
        fingerprint=request_fingerprint,
        expires_at=idempotency_expires_at,
    )
    return _journal(db, tenant_id, UUID(str(outcome.result["journal_id"])))


def _record_account_change(
    session: Session,
    *,
    tenant_id: UUID,
    account: Account,
    kind: AccountChangeKind,
    reason: str,
    actor: str,
    evidence: Mapping[str, object],
    occurred_at: datetime,
    code: str,
    account_kind: AccountKind,
    posting_allowed: bool,
    is_active: bool,
) -> None:
    """Append the history row, then apply the change to the same account.

    The row is flushed first: the database guard refuses any code or flag
    change that is not matched by a history row of the same transaction.
    """
    session.add(
        AccountChange(
            tenant_id=tenant_id,
            account_id=account.id,
            change_kind=kind.value,
            old_code=account.code,
            new_code=code,
            old_kind=account.kind.value,
            new_kind=account_kind.value,
            old_posting_allowed=account.posting_allowed,
            new_posting_allowed=posting_allowed,
            old_is_active=account.is_active,
            new_is_active=is_active,
            reason=reason,
            actor_ref=actor,
            evidence=dict(evidence),
            occurred_at=occurred_at,
        )
    )
    session.flush()
    account.code = code
    account.kind = account_kind
    account.posting_allowed = posting_allowed
    account.is_active = is_active
    account.updated_at = occurred_at
    session.flush()


def _maintenance(
    db: Session,
    *,
    scope: TenantScope,
    scope_name: str,
    payload: Mapping[str, object],
    apply: Callable[[Session, UUID], None],
    idempotency_key: str,
    idempotency_expires_at: datetime | None,
) -> Account:
    tenant_id = scope.tenant_id
    account_id = UUID(str(payload["account_id"]))

    def operation(session: Session) -> Mapping[str, object]:
        apply(session, tenant_id)
        return {"account_id": str(account_id)}

    outcome = execute_once(
        db,
        tenant_id=tenant_id,
        scope=scope_name,
        key=idempotency_key,
        operation=operation,
        fingerprint=fingerprint_of(payload),
        expires_at=idempotency_expires_at,
    )
    return _account(db, tenant_id, UUID(str(outcome.result["account_id"])))


def has_bookings(db: Session, tenant_id: UUID, account_id: UUID) -> bool:
    """A booked account keeps its code and kind."""
    return (
        db.scalar(
            select(PostedLedgerLine.id)
            .where(
                PostedLedgerLine.tenant_id == tenant_id,
                PostedLedgerLine.account_id == account_id,
            )
            .limit(1)
        )
        is not None
    )


def recode_account(
    db: Session,
    *,
    scope: TenantScope,
    command: RecodeAccount,
    idempotency_key: str,
    idempotency_expires_at: datetime | None,
    changed_at: datetime,
) -> Account:
    """Change the code of an account nothing is booked on yet.

    The new code is unique per tenant and must match the chart policy pattern
    when one is supplied. The history row records the old and the new code.
    """
    payload = command.fingerprint_payload()
    pattern = None
    if command.code_pattern is not None:
        try:
            pattern = re.compile(command.code_pattern)
        except re.error as exc:
            raise InvalidAccount("account code pattern is not a valid pattern") from exc

    def apply(session: Session, tenant_id: UUID) -> None:
        account = _account(session, tenant_id, command.account_id, lock=True)
        new_code = str(payload["new_code"])
        if pattern is not None and pattern.fullmatch(new_code) is None:
            raise InvalidAccount("account code does not match the chart code policy")
        if new_code == account.code:
            raise InvalidAccount("the new account code equals the current code")
        if has_bookings(session, tenant_id, account.id):
            raise InvalidAccount("a booked account keeps its code")
        clash = session.scalar(
            select(Account.id).where(
                Account.tenant_id == tenant_id,
                Account.code == new_code,
                Account.id != account.id,
            )
        )
        if clash is not None:
            raise Conflict("account code already exists")
        try:
            with conflict_savepoint(session):
                _record_account_change(
                    session,
                    tenant_id=tenant_id,
                    account=account,
                    kind=AccountChangeKind.RECODE,
                    reason=str(payload["reason"]),
                    actor=str(payload["actor"]),
                    evidence={"code_pattern": command.code_pattern},
                    occurred_at=changed_at,
                    code=new_code,
                    account_kind=account.kind,
                    posting_allowed=account.posting_allowed,
                    is_active=account.is_active,
                )
        except IntegrityError as exc:
            raise Conflict("account code already exists") from exc

    return _maintenance(
        db,
        scope=scope,
        scope_name="accounting.recode_account",
        payload=payload,
        apply=apply,
        idempotency_key=idempotency_key,
        idempotency_expires_at=idempotency_expires_at,
    )


def update_account_flags(
    db: Session,
    *,
    scope: TenantScope,
    command: UpdateAccountFlags,
    idempotency_key: str,
    idempotency_expires_at: datetime | None,
    changed_at: datetime,
) -> Account:
    """Correct the control/posting flags; posted history is not touched."""
    payload = command.fingerprint_payload()

    def apply(session: Session, tenant_id: UUID) -> None:
        account = _account(session, tenant_id, command.account_id, lock=True)
        kind = command.kind if command.kind is not None else account.kind
        allowed = (
            command.posting_allowed
            if command.posting_allowed is not None
            else account.posting_allowed
        )
        if kind == account.kind and allowed == account.posting_allowed:
            raise InvalidAccount("the flags already have the requested values")
        if kind != AccountKind.POSTING and allowed:
            raise InvalidAccount("only a posting account can allow journal posting")
        if allowed and not account.is_active:
            raise InvalidAccount("a retired account cannot allow journal posting")
        if kind != AccountKind.POSTING and account.kind == AccountKind.POSTING:
            posted = session.scalar(
                select(PostedLedgerLine.id)
                .where(
                    PostedLedgerLine.tenant_id == tenant_id,
                    PostedLedgerLine.account_id == account.id,
                )
                .limit(1)
            )
            if posted is not None:
                raise InvalidAccount(
                    "an account with posted ledger lines cannot stop being a "
                    "posting account"
                )
        if kind == AccountKind.POSTING:
            has_children = session.scalar(
                select(Account.id)
                .where(Account.tenant_id == tenant_id, Account.parent_id == account.id)
                .limit(1)
            )
            if has_children is not None:
                raise InvalidAccount("a parent account cannot be a posting account")
        _record_account_change(
            session,
            tenant_id=tenant_id,
            account=account,
            kind=AccountChangeKind.FLAGS,
            reason=str(payload["reason"]),
            actor=str(payload["actor"]),
            evidence={},
            occurred_at=changed_at,
            code=account.code,
            account_kind=kind,
            posting_allowed=allowed,
            is_active=account.is_active,
        )

    return _maintenance(
        db,
        scope=scope,
        scope_name="accounting.update_account_flags",
        payload=payload,
        apply=apply,
        idempotency_key=idempotency_key,
        idempotency_expires_at=idempotency_expires_at,
    )


def retire_account(
    db: Session,
    *,
    scope: TenantScope,
    command: RetireAccount,
    idempotency_key: str,
    idempotency_expires_at: datetime | None,
    changed_at: datetime,
) -> Account:
    """Make an account inactive and non-posting, refusing live use.

    Refused while the account holds a posted balance, a draft journal line, an
    active child account, or when the caller attests open subledger items.
    """
    payload = command.fingerprint_payload()

    def apply(session: Session, tenant_id: UUID) -> None:
        account = _account(session, tenant_id, command.account_id, lock=True)
        if not account.is_active:
            raise InvalidAccount("the account is already retired")
        if command.open_subledger_items > 0:
            raise InvalidAccount(
                "an account with open subledger items cannot be retired"
            )
        debit, credit = session.execute(
            select(
                func.coalesce(func.sum(PostedLedgerLine.debit), 0),
                func.coalesce(func.sum(PostedLedgerLine.credit), 0),
            ).where(
                PostedLedgerLine.tenant_id == tenant_id,
                PostedLedgerLine.account_id == account.id,
            )
        ).one()
        balance = _money(Decimal(debit) - Decimal(credit))
        if balance != 0:
            raise InvalidAccount("an account with a balance cannot be retired")
        draft_line = session.scalar(
            select(JournalLine.id)
            .join(
                JournalEntry,
                (JournalEntry.tenant_id == JournalLine.tenant_id)
                & (JournalEntry.id == JournalLine.journal_id),
            )
            .where(
                JournalLine.tenant_id == tenant_id,
                JournalLine.account_id == account.id,
                JournalEntry.status.in_(UNBOOKED),
            )
            .limit(1)
        )
        if draft_line is not None:
            raise InvalidAccount("an account used by a draft journal cannot be retired")
        child = session.scalar(
            select(Account.id)
            .where(
                Account.tenant_id == tenant_id,
                Account.parent_id == account.id,
                Account.is_active.is_(True),
            )
            .limit(1)
        )
        if child is not None:
            raise InvalidAccount(
                "an account with active child accounts cannot be retired"
            )
        _record_account_change(
            session,
            tenant_id=tenant_id,
            account=account,
            kind=AccountChangeKind.RETIRE,
            reason=str(payload["reason"]),
            actor=str(payload["actor"]),
            evidence={
                "posted_balance": str(balance),
                "open_subledger_items": command.open_subledger_items,
            },
            occurred_at=changed_at,
            code=account.code,
            account_kind=account.kind,
            posting_allowed=False,
            is_active=False,
        )

    return _maintenance(
        db,
        scope=scope,
        scope_name="accounting.retire_account",
        payload=payload,
        apply=apply,
        idempotency_key=idempotency_key,
        idempotency_expires_at=idempotency_expires_at,
    )


def activate_account(
    db: Session,
    *,
    scope: TenantScope,
    command: ActivateAccount,
    idempotency_key: str,
    idempotency_expires_at: datetime | None,
    changed_at: datetime,
) -> Account:
    """Reactivate a retired account (posting stays off unless requested)."""
    payload = command.fingerprint_payload()

    def apply(session: Session, tenant_id: UUID) -> None:
        account = _account(session, tenant_id, command.account_id, lock=True)
        if account.is_active:
            raise InvalidAccount("the account is already active")
        if command.posting_allowed and account.kind != AccountKind.POSTING:
            raise InvalidAccount("only a posting account can allow journal posting")
        category = _category(session, tenant_id, account.category_id)
        if not category.is_active:
            raise InvalidAccount("account category is inactive")
        _record_account_change(
            session,
            tenant_id=tenant_id,
            account=account,
            kind=AccountChangeKind.ACTIVATE,
            reason=str(payload["reason"]),
            actor=str(payload["actor"]),
            evidence={},
            occurred_at=changed_at,
            code=account.code,
            account_kind=account.kind,
            posting_allowed=command.posting_allowed,
            is_active=True,
        )

    return _maintenance(
        db,
        scope=scope,
        scope_name="accounting.activate_account",
        payload=payload,
        apply=apply,
        idempotency_key=idempotency_key,
        idempotency_expires_at=idempotency_expires_at,
    )


__all__ = [
    "activate_account",
    "approve_journal",
    "create_account",
    "create_account_category",
    "create_dimension",
    "create_dimension_value",
    "create_fiscal_period",
    "create_fiscal_year",
    "create_journal",
    "lock_period",
    "mark_cash_account",
    "note_asked",
    "open_period",
    "post_journal",
    "recode_account",
    "reopen_period",
    "retire_account",
    "reverse_journal",
    "send_back_journal",
    "send_in_journal",
    "soft_close_period",
    "update_account_flags",
    "void_draft_journal",
]
