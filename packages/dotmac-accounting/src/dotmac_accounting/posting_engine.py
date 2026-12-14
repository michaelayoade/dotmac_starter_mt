"""The posting-intake engine (GAP-7 A2): receive, retry, preview.

``receive`` records one ``accounting.posting.consequence.v1`` exactly once per
source identity and drives it to a terminal state or to a *waiting* state that
heals by retry. Nothing here commits or rolls back: the caller owns the
transaction (the engine only adds, flushes and uses savepoints).

Rules implemented (design GAP7 sections 2-5, REVIEW-R1/R1b rulings):

* exactly once: the intake row is unique per tenant and source identity; the
  journal is unique through its own source identity; the same identity with a
  different consequence digest is a recorded conflict (never a second posting);
* ordering: rows post in ``sequence`` order per ``partition_key``; an earlier
  non-terminal row of the partition holds later ones (``predecessor_pending``);
* opening items follow ``opening_items`` (``carried`` or ``clearing``), the seal
  reconciliation (``record_opening_seal``) and ``held_release``;
* output-VAT timing is applied per document issue date (design 5.8);
* closed periods follow ``closed_period_policy`` (design 5.7);
* an exact negation is posted with ``reverse_journal`` of the predecessor.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.idempotency import execute_once, fingerprint_of
from dotmac_kernel.transactions import conflict_savepoint
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from dotmac_accounting.contracts import (
    AccountKind,
    Conflict,
    CreateJournal,
    IntakeNotEnabled,
    InvalidAccount,
    InvalidDimension,
    InvalidPeriod,
    InvalidTransition,
    JournalKind,
    JournalLineInput,
    JournalStatus,
    PeriodStatus,
    PostingConfigRefused,
    PostInReopenedPeriod,
    ReverseJournal,
    SourceIdentity,
)
from dotmac_accounting.models import (
    Account,
    AccountCategory,
    FiscalPeriod,
    JournalEntry,
    JournalLine,
    PostingIntakeConflict,
    PostingIntakeRow,
    PostingOpeningSeal,
)
from dotmac_accounting.posting_catalogue import WILDCARD, RoleCatalogue
from dotmac_accounting.posting_config import (
    _phase_maps,
    rules_approval_reference,
    timing_digest,
)
from dotmac_accounting.posting_contract import (
    ContractViolation,
    Disposition,
    IntakeResult,
    IntakeState,
    IntakeStatus,
    OpeningAdmission,
    OpeningSealSummaryLike,
    PostingConsequenceV1,
    PreviewJournal,
    PreviewLine,
    RefusalReason,
    WaitingReason,
    WindowState,
)
from dotmac_accounting.posting_health import (
    ObservationCode,
    ObservationSeverity,
    PostingObservation,
    emit,
)
from dotmac_accounting.posting_runtime import (
    PostingRuntime,
    PostingSettings,
    SummaryInvalid,
    WindowSummaryLike,
    coerce_seal_summary,
    coerce_window_summary,
    is_enabled,
    load_settings,
    read_rules,
)
from dotmac_accounting.posting_settings import (
    AT_ISSUE,
    HOLD,
    timing_in_force,
)
from dotmac_accounting.posting_windows import (
    STALE_AFTER,
    admission_of,
    aware,
    get_seal,
    refresh_seal,
    seal_statement_digest,
    stored_seal_digest,
    touch_window_for_row,
)
from dotmac_accounting.posting_windows import (
    reconcile_window as _reconcile_window,
)
from dotmac_accounting.service import (
    _tenant_lock,
    create_journal,
    post_journal,
    reverse_journal,
)

logger = logging.getLogger("dotmac_accounting.posting_engine")

POSTED_BY = "accounting.posting_intake"
_TERMINAL = ("posted", "no_posting", "refused")
_OPEN_STATES = ("received", "waiting")
#: Most rows one ``retry_due`` pass evaluates.
RETRY_BATCH = 500
_BACKOFF_STEP_SECONDS = 60
_BACKOFF_MAX_SECONDS = 300

#: ISO 4217 minor-unit exponents other than 2 (every other code uses 2).
CURRENCY_EXPONENTS: Mapping[str, int] = {
    "BIF": 0, "CLP": 0, "DJF": 0, "GNF": 0, "ISK": 0, "JPY": 0, "KMF": 0,
    "KRW": 0, "PYG": 0, "RWF": 0, "UGX": 0, "VND": 0, "VUV": 0, "XAF": 0,
    "XOF": 0, "XPF": 0, "BHD": 3, "IQD": 3, "JOD": 3, "KWD": 3, "LYD": 3,
    "OMR": 3, "TND": 3,
}  # fmt: skip


def currency_exponent(code: str) -> int:
    return CURRENCY_EXPONENTS.get(code, 2)


# --------------------------------------------------------------------------
# Plan: what a consequence resolves to (no writes)
# --------------------------------------------------------------------------


@dataclass
class Plan:
    state: IntakeState
    waiting: WaitingReason | None = None
    refusal: RefusalReason | None = None
    detail: dict[str, Any] | None = None
    action: str = "none"  # none | post | reverse
    journal_lines: list[JournalLineInput] = field(default_factory=list)
    preview_lines: list[PreviewLine] = field(default_factory=list)
    entry_date: date | None = None
    posting_date: date | None = None
    moved_reason: str | None = None
    approval_reference: str | None = None
    timing_digest: str | None = None
    transfer_suppressed: int = 0
    reverse_journal_id: UUID | None = None
    adopt: JournalEntry | None = None
    description: str = ""


def _wait(waiting: WaitingReason, /, **detail: Any) -> Plan:
    return Plan(IntakeState.WAITING, waiting=waiting, detail=detail or None)


def _refuse(refusal: RefusalReason, /, **detail: Any) -> Plan:
    return Plan(IntakeState.REFUSED, refusal=refusal, detail=detail or None)


def _no_posting(**detail: Any) -> Plan:
    return Plan(IntakeState.NO_POSTING, detail=detail or None)


@dataclass
class Ctx:
    db: Session
    scope: TenantScope
    runtime: PostingRuntime
    settings: PostingSettings
    now: datetime
    _enabled: dict[str, bool] = field(default_factory=dict)
    reopen_note: str | None = None

    @property
    def tenant_id(self) -> UUID:
        return self.scope.tenant_id

    def is_enabled(self, owner: str) -> bool:
        """``enabled.<owner>``, read once per owner per pass (the kill switch)."""
        if owner not in self._enabled:
            self._enabled[owner] = is_enabled(self.db, self.tenant_id, owner)
        return self._enabled[owner]


def make_ctx(db: Session, scope: TenantScope, runtime: PostingRuntime) -> Ctx:
    return Ctx(
        db=db,
        scope=scope,
        runtime=runtime,
        settings=load_settings(db, scope.tenant_id),
        now=aware(runtime.clock()),
    )


def _identity_digest(owner: str, kind: str, document_id: str, version: str) -> str:
    return hashlib.sha256(
        "|".join((owner, kind, document_id, version)).encode()
    ).hexdigest()


def idempotency_key(source: Any, step: str) -> str:
    """``post:<owner>:<kind>:<id>:<version>:<step>``, at most 200 characters (a
    longer identity is replaced by its digest, which is still unique)."""
    parts = (source.owner, source.document_kind, source.document_id, source.version)
    raw = "post:" + ":".join(parts) + f":{step}"
    if len(raw) <= 200:
        return raw
    return f"post:{_identity_digest(*parts)}:{step}"


def journal_number(prefix: str, source: Any, *, reversal: bool = False) -> str:
    digest = _identity_digest(
        source.owner, source.document_kind, source.document_id, source.version
    )[:20].upper()
    return f"{prefix}{'R' if reversal else ''}{digest}"


def _journal_by_identity(
    db: Session, tenant_id: UUID, source: Any
) -> JournalEntry | None:
    return db.scalar(
        select(JournalEntry).where(
            JournalEntry.tenant_id == tenant_id,
            JournalEntry.source_owner == source.owner,
            JournalEntry.source_document_kind == source.document_kind,
            JournalEntry.source_document_id == source.document_id,
            JournalEntry.source_version == source.version,
        )
    )


def _row_by_identity(
    db: Session, tenant_id: UUID, owner: str, kind: str, document_id: str, version: str
) -> PostingIntakeRow | None:
    return db.scalar(
        select(PostingIntakeRow).where(
            PostingIntakeRow.tenant_id == tenant_id,
            PostingIntakeRow.owner == owner,
            PostingIntakeRow.document_kind == kind,
            PostingIntakeRow.document_id == document_id,
            PostingIntakeRow.version == version,
        )
    )


# ---- period policy (design 5.7) ---------------------------------------------


def _period_plan(
    ctx: Ctx, business_date: date, reopen_token: UUID | None
) -> tuple[date, str | None] | Plan:
    """``(posting_date, moved_reason)`` or a waiting Plan."""
    db, tenant = ctx.db, ctx.tenant_id
    periods = list(
        db.scalars(
            select(FiscalPeriod).where(
                FiscalPeriod.tenant_id == tenant,
                FiscalPeriod.start_date <= business_date,
                FiscalPeriod.end_date >= business_date,
            )
        )
    )
    regular = [p for p in periods if not p.is_adjustment]
    if len(regular) > 1:
        return _wait(WaitingReason.PERIOD_NOT_OPEN, period="ambiguous")
    hold = ctx.settings.policy == HOLD
    moved_reason: str | None
    if not regular:
        if not periods:
            return _wait(WaitingReason.PERIOD_NOT_OPEN, period="none")
        moved_reason = "period_moved"  # only an adjustment period holds the date
    else:
        period = regular[0]
        status = period.status
        if status is PeriodStatus.OPEN:
            return business_date, None
        if status is PeriodStatus.FUTURE:
            return _wait(WaitingReason.PERIOD_NOT_OPEN, period="future")
        if status is PeriodStatus.REOPENED:
            if reopen_token is not None and reopen_token == period.reopen_token:
                return business_date, None
            if hold:
                return _wait(WaitingReason.PERIOD_NOT_OPEN, period="reopened")
            moved_reason = "period_moved"
        elif status is PeriodStatus.SOFT_CLOSED:
            if hold:
                return _wait(WaitingReason.PERIOD_NOT_OPEN, period="soft_closed")
            moved_reason = "period_moved"
        else:  # LOCKED: never postable; both policies fall back to next open
            moved_reason = "period_locked_moved"
    following = db.scalar(
        select(func.min(FiscalPeriod.start_date)).where(
            FiscalPeriod.tenant_id == tenant,
            FiscalPeriod.status == PeriodStatus.OPEN,
            FiscalPeriod.is_adjustment.is_(False),
            FiscalPeriod.start_date > business_date,
        )
    )
    if following is None:
        return _wait(WaitingReason.PERIOD_NOT_OPEN, period="no_open_period")
    return following, moved_reason


# ---- line resolution ----------------------------------------------------------


@dataclass
class _Mapped:
    role: str
    keys: tuple[tuple[str, str], ...]
    amount: int
    memo: str | None
    account_id: UUID
    group: tuple[str, str, str] | None  # tax group (key_name, key_value, issued_on)


def _lookup(
    rules: dict[str, Any],
    role: str,
    key_name: str | None,
    key_value: str | None,
    wildcard: bool,
) -> str | None:
    entry = rules.get(role)
    if entry is None:
        return None
    if key_name is None:
        return entry if isinstance(entry, str) else None
    if isinstance(entry, str):
        return None
    values = entry.get(key_name, {})
    found: str | None = values.get(key_value)
    if found is None and wildcard:
        found = values.get(WILDCARD)
    return found


def _line_key(spec: Any, keys: dict[str, str]) -> tuple[str | None, str | None]:
    for name in spec.mapping_keys:
        if name in keys:
            return name, keys[name]
    return None, None


def _resolve_lines(
    ctx: Ctx, m: PostingConsequenceV1, catalogue: RoleCatalogue, rules: dict[str, Any]
) -> tuple[list[_Mapped], int] | Plan:
    """Account every line, apply the output-VAT regime and net at-issue groups."""
    deferred_map, due_map = _phase_maps(rules, catalogue)
    mapped: list[_Mapped] = []
    for line in m.lines:
        spec = catalogue.roles[line.role]
        keys = line.key_map()
        key_name, key_value = _line_key(spec, keys)
        group: tuple[str, str, str] | None = None
        account: str | None
        if (
            spec.tax_phase is not None
            and key_name is not None
            and key_value is not None
        ):
            issued_on = keys["document_issued_on"]
            try:
                regime = timing_in_force(
                    ctx.settings.timing_rows, date.fromisoformat(issued_on)
                )
            except PostingConfigRefused as exc:
                return _wait(
                    WaitingReason.ACCOUNT_UNMAPPED, role=line.role, reason=exc.code
                )
            pair = (key_name, key_value)
            if regime == AT_ISSUE:
                account = due_map.get(pair)
                group = (key_name, key_value, issued_on)
            else:
                account = (
                    deferred_map if spec.tax_phase == "deferred" else due_map
                ).get(pair)
        else:
            account = _lookup(
                rules, line.role, key_name, key_value, spec.wildcard_allowed
            )
        if account is None:
            return _wait(
                WaitingReason.ACCOUNT_UNMAPPED,
                role=line.role,
                key_name=key_name or "",
                key_value=key_value or "",
            )
        mapped.append(
            _Mapped(
                line.role, line.keys, line.amount, line.memo_code, UUID(account), group
            )
        )
    # at_issue: net each (tax key, issue date) group to one line, drop it if zero.
    out: list[_Mapped] = []
    suppressed = 0
    seen: dict[tuple[str, str, str], list[_Mapped]] = {}
    for item in mapped:
        if item.group is None:
            out.append(item)
        else:
            seen.setdefault(item.group, []).append(item)
    for members in seen.values():
        net = sum(i.amount for i in members)
        if net == 0:
            suppressed += len(members)
        else:
            suppressed += len(members) - 1
            first = members[0]
            out.append(
                _Mapped(
                    first.role,
                    first.keys,
                    net,
                    first.memo,
                    first.account_id,
                    first.group,
                )
            )
    return out, suppressed


def _check_accounts(
    ctx: Ctx, items: list[_Mapped], catalogue: RoleCatalogue
) -> tuple[dict[UUID, Account], Plan | None]:
    """Re-run the active/postable/class checks at posting time (R1 Q9)."""
    ids = {i.account_id for i in items}
    found: dict[UUID, tuple[Account, AccountCategory]] = {}
    if ids:
        for account, category in ctx.db.execute(
            select(Account, AccountCategory)
            .join(
                AccountCategory,
                (AccountCategory.tenant_id == Account.tenant_id)
                & (AccountCategory.id == Account.category_id),
            )
            .where(Account.tenant_id == ctx.tenant_id, Account.id.in_(ids))
        ):
            found[account.id] = (account, category)
    for item in items:
        pair = found.get(item.account_id)
        if pair is None:
            return {}, _wait(
                WaitingReason.ACCOUNT_UNMAPPED,
                role=item.role,
                reason="account_not_found",
            )
        account, category = pair
        if (
            not account.is_active
            or not account.posting_allowed
            or account.kind is not AccountKind.POSTING
        ):
            return {}, _wait(
                WaitingReason.ACCOUNT_UNMAPPED,
                role=item.role,
                reason="account_not_postable",
            )
        if not catalogue.roles[item.role].admits_class(category.account_class):
            return {}, _wait(
                WaitingReason.ACCOUNT_UNMAPPED,
                role=item.role,
                reason="account_class_not_allowed",
            )
    return {k: v[0] for k, v in found.items()}, None


def _swap_multiset(
    lines: Any,
) -> list[tuple[str, tuple[tuple[str, str], ...], int, str | None]]:
    return sorted(
        (ln.role, tuple(sorted(ln.keys)), ln.amount, ln.memo_code) for ln in lines
    )


def _lines_negate(a: PostingConsequenceV1, b: PostingConsequenceV1) -> bool:
    negated = sorted(
        (ln.role, tuple(sorted(ln.keys)), -ln.amount, ln.memo_code) for ln in b.lines
    )
    return _swap_multiset(a.lines) == negated


# ---- the plan --------------------------------------------------------------


def _partition_blocked(
    ctx: Ctx, m: PostingConsequenceV1, row: PostingIntakeRow | None
) -> bool:
    stmt = select(PostingIntakeRow).where(
        PostingIntakeRow.tenant_id == ctx.tenant_id,
        PostingIntakeRow.owner == m.source.owner,
        PostingIntakeRow.partition_key == m.partition_key,
        PostingIntakeRow.state.in_(_OPEN_STATES),
    )
    mine = tuple(m.sequence)
    for other in ctx.db.scalars(stmt):
        if row is not None and other.id == row.id:
            continue
        if tuple(other.sequence) < mine:
            return True
    return False


def plan_consequence(
    ctx: Ctx,
    m: PostingConsequenceV1,
    row: PostingIntakeRow | None,
    *,
    ordering: bool,
    reopen_token: UUID | None = None,
) -> Plan:
    """Decide what ``m`` resolves to. Reads only; never writes."""
    owner = m.source.owner
    catalogue = ctx.runtime.catalogues.get(owner)
    s = ctx.settings
    src, rev = m.source, m.reverses

    if rev is not None and (
        rev.owner,
        rev.document_kind,
        rev.document_id,
        rev.version,
    ) == (
        src.owner,
        src.document_kind,
        src.document_id,
        src.version,
    ):
        return _refuse(RefusalReason.NEGATION_MISMATCH, why="reverses_itself")
    if m.currency == s.functional_currency and (
        m.minor_units != currency_exponent(m.currency) or m.exchange_rate != Decimal(1)
    ):
        # a non-functional currency waits fx_unsupported, so a gap in the ISO
        # exponent table can never become a terminal refusal (R2 nit 3)
        return _refuse(RefusalReason.CURRENCY_INCONSISTENT)
    if m.lines:
        undeclared = catalogue.undeclared_roles(m.lines)
        if undeclared:
            return _refuse(RefusalReason.UNDECLARED_ROLE, roles=",".join(undeclared))
        for line in m.lines:
            problems = catalogue.line_key_problems(line)
            if problems:
                return _refuse(
                    RefusalReason.ROLE_KEY_MISMATCH,
                    role=line.role,
                    problems=",".join(problems),
                )
        if m.unbalanced_by() != 0:
            return _refuse(RefusalReason.UNBALANCED, by=m.unbalanced_by())

    if m.disposition is Disposition.NO_POSTING:
        return _no_posting(reason=m.reason_code or "")

    negation = m.exact_negation and rev is not None
    posting_opening = False
    if m.disposition is Disposition.OPENING:
        opening = m.opening
        if opening is None:  # the wire rules make this unreachable
            return _refuse(RefusalReason.ROLE_KEY_MISMATCH, why="opening_missing")
        if s.opening_items == "carried":
            return _plan_carried_opening(ctx, m, opening.admission, opening.window_ref)
        posting_opening = True  # clearing: post the lines whatever the admission
    del posting_opening

    if ordering and _partition_blocked(ctx, m, row):
        return _wait(WaitingReason.PREDECESSOR_PENDING, why="partition_order")
    if not s.functional_currency:
        return _wait(WaitingReason.FX_UNSUPPORTED, why="functional_currency_unset")
    if m.currency != s.functional_currency:
        return _wait(WaitingReason.FX_UNSUPPORTED, currency=m.currency)

    reverse_target: JournalEntry | None = None
    if negation:
        if rev is None:
            return _refuse(RefusalReason.NEGATION_MISMATCH, why="no_reverses")
        decided = _plan_negation(ctx, m)
        if isinstance(decided, Plan):
            return decided
        reverse_target = decided

    # stored rows keep the date they were received under; only a preview
    # recomputes it (R2 F4)
    business_date = (
        row.business_date if row is not None else m.business_date_in(s.timezone)
    )
    when = _period_plan(ctx, business_date, reopen_token)
    if isinstance(when, Plan):
        return when
    posting_date, moved_reason = when

    description = f"{src.owner} {src.document_kind} {src.document_id} v{src.version}"
    if moved_reason:
        description += f" (dated {business_date.isoformat()}, {moved_reason})"
    timing_hash = timing_digest(s.timing_rows)

    if reverse_target is not None:
        return Plan(
            IntakeState.POSTED,
            action="reverse",
            reverse_journal_id=reverse_target.id,
            entry_date=business_date,
            posting_date=posting_date,
            moved_reason=moved_reason,
            timing_digest=timing_hash,
            description=description,
        )

    rules = read_rules(ctx.db, ctx.tenant_id, owner)
    resolved = _resolve_lines(ctx, m, catalogue, rules)
    if isinstance(resolved, Plan):
        return resolved
    items, suppressed = resolved
    if not items:
        plan = _no_posting(reason="net_zero")
        plan.transfer_suppressed = suppressed
        return plan
    accounts, refusal = _check_accounts(ctx, items, catalogue)
    if refusal is not None:
        return refusal
    approval = f"{rules_approval_reference(owner, rules)};timing@{timing_hash[:12]}"
    if reopen_token is not None and ctx.reopen_note:
        approval = f"{approval};{ctx.reopen_note}"[:255]
    scale = Decimal(10) ** -m.minor_units
    journal_lines: list[JournalLineInput] = []
    preview: list[PreviewLine] = []
    for item in items:
        value = abs(item.amount) * scale
        debit, credit = (value, Decimal(0)) if item.amount > 0 else (Decimal(0), value)
        journal_lines.append(
            JournalLineInput(
                account_id=item.account_id,
                debit=debit,
                credit=credit,
                description=item.memo or item.role,
            )
        )
        preview.append(
            PreviewLine(
                account_id=item.account_id,
                account_code=accounts[item.account_id].code,
                debit=debit,
                credit=credit,
                role=item.role,
                keys=item.keys,
            )
        )
    return Plan(
        IntakeState.POSTED,
        action="post",
        journal_lines=journal_lines,
        preview_lines=preview,
        entry_date=business_date,
        posting_date=posting_date,
        moved_reason=moved_reason,
        approval_reference=approval,
        timing_digest=timing_hash,
        transfer_suppressed=suppressed,
        description=description,
    )


def _plan_carried_opening(
    ctx: Ctx, m: PostingConsequenceV1, admission: OpeningAdmission, window_ref: str
) -> Plan:
    """R1b section 8 and 10 under ``opening_items = carried``."""
    if admission is OpeningAdmission.POST_SEAL:
        return _refuse(RefusalReason.OPENING_AFTER_SEAL, window_ref=window_ref)
    seal = get_seal(ctx.db, ctx.tenant_id, m.source.owner, window_ref)
    if admission is OpeningAdmission.PRE_SEAL:
        if seal is not None and seal.state == "reconciled":
            return _no_posting(reason="opening_carried", window_ref=window_ref)
        return _wait(WaitingReason.OPENING_SEAL_PENDING, window_ref=window_ref)
    # held_release: the seal statement must be known; then the held list decides
    if seal is None:
        return _wait(WaitingReason.OPENING_SEAL_PENDING, window_ref=window_ref)
    if m.partition_key in set(seal.held_partition_keys):
        return _no_posting(reason="opening_held_release", window_ref=window_ref)
    return _refuse(
        RefusalReason.OPENING_AFTER_SEAL, window_ref=window_ref, why="not_held"
    )


def _plan_negation(ctx: Ctx, m: PostingConsequenceV1) -> JournalEntry | Plan:
    """Resolve the predecessor of an exact negation (R1b section 10)."""
    rev = m.reverses
    if rev is None:
        return _refuse(RefusalReason.NEGATION_MISMATCH, why="no_reverses")
    pred = _row_by_identity(
        ctx.db,
        ctx.tenant_id,
        rev.owner,
        rev.document_kind,
        rev.document_id,
        rev.version,
    )
    journal: JournalEntry | None
    if pred is not None:
        if pred.source_fingerprint != rev.fingerprint:
            return _refuse(RefusalReason.NEGATION_MISMATCH, why="fingerprint")
        if m.lines:
            try:
                before = PostingConsequenceV1.from_payload(pred.payload)
            except ContractViolation:  # pragma: no cover - stored rows are valid
                return _refuse(
                    RefusalReason.NEGATION_MISMATCH, why="predecessor_unreadable"
                )
            if not _lines_negate(m, before):
                return _refuse(RefusalReason.NEGATION_MISMATCH, why="lines")
        if pred.state == "no_posting":
            return _no_posting(reason="predecessor_no_posting")
        if pred.state in _OPEN_STATES:
            return _wait(WaitingReason.PREDECESSOR_PENDING, why="reversed_row")
        if pred.state == "refused" or pred.journal_id is None:
            return _refuse(RefusalReason.PREDECESSOR_UNPOSTED)
        journal = ctx.db.get(JournalEntry, pred.journal_id)
    else:
        journal = _journal_by_identity(ctx.db, ctx.tenant_id, rev)
        if journal is not None and journal.source_fingerprint != rev.fingerprint:
            return _refuse(RefusalReason.PREDECESSOR_UNPOSTED, why="fingerprint")
    if journal is None and pred is None and m.lines:
        # Non-empty lines mean the producer DID project the predecessor, so its
        # consequence will arrive (an unordered at-least-once transport can
        # deliver the reversal first): wait, never refuse (R2 F3).
        return _wait(WaitingReason.PREDECESSOR_PENDING, why="predecessor_not_received")
    if journal is None or journal.status not in (
        JournalStatus.POSTED,
        JournalStatus.REVERSED,
    ):
        return _refuse(RefusalReason.PREDECESSOR_UNPOSTED)
    if journal.status is JournalStatus.REVERSED:
        return _refuse(RefusalReason.NEGATION_MISMATCH, why="already_reversed")
    return journal


# --------------------------------------------------------------------------
# Apply: write a plan
# --------------------------------------------------------------------------


def _backoff(attempts: int) -> timedelta:
    return timedelta(
        seconds=min(_BACKOFF_STEP_SECONDS * max(attempts, 1), _BACKOFF_MAX_SECONDS)
    )


def _observe(
    ctx: Ctx,
    code: ObservationCode,
    row: PostingIntakeRow,
    severity: ObservationSeverity,
    detail: Mapping[str, str | int] | None = None,
) -> None:
    emit(
        ctx.runtime.health,
        PostingObservation(
            code=code,
            severity=severity,
            tenant_id=ctx.tenant_id,
            owner=row.owner,
            key=f"{code.value}:{row.owner}:{row.document_kind}:{row.document_id}:{row.version}",
            detail={"document_kind": row.document_kind, **(detail or {})},
        ),
    )


def _settle(
    row: PostingIntakeRow, plan: Plan, ctx: Ctx, journal_id: UUID | None = None
) -> None:
    changed = row.state != plan.state.value or row.waiting_reason != (
        plan.waiting.value if plan.waiting else None
    )
    row.attempts = (row.attempts or 0) + 1
    row.last_attempt_at = ctx.now
    row.state = plan.state.value
    row.waiting_reason = plan.waiting.value if plan.waiting else None
    row.refusal_reason = plan.refusal.value if plan.refusal else None
    row.wait_detail = plan.detail
    row.journal_id = journal_id
    row.posting_date = plan.posting_date
    row.moved_reason = plan.moved_reason
    row.transfer_suppressed = plan.transfer_suppressed
    row.timing_digest = plan.timing_digest
    row.approval_reference = plan.approval_reference
    if plan.state is IntakeState.WAITING:
        row.next_attempt_at = ctx.now + _backoff(row.attempts)
        row.resolved_at = None
    else:
        row.next_attempt_at = None
        row.resolved_at = ctx.now
    if changed:
        row.state_changed_at = ctx.now
    ctx.db.flush()
    if plan.state is IntakeState.REFUSED:
        _observe(
            ctx,
            ObservationCode.INTAKE_REFUSED,
            row,
            ObservationSeverity.CRITICAL,
            {"reason": plan.refusal.value if plan.refusal else ""},
        )
    elif plan.waiting is WaitingReason.FX_UNSUPPORTED:
        _observe(
            ctx,
            ObservationCode.FX_UNSUPPORTED,
            row,
            ObservationSeverity.WARNING,
            {"currency": row.currency},
        )


def _record_conflict(
    ctx: Ctx,
    *,
    owner: str,
    subject_kind: str,
    kind: str,
    document_id: str,
    version: str,
    existing_digest: str,
    received_digest: str,
    existing_state: str | None,
) -> None:
    try:
        with conflict_savepoint(ctx.db):
            ctx.db.add(
                PostingIntakeConflict(
                    tenant_id=ctx.tenant_id,
                    owner=owner,
                    subject_kind=subject_kind,
                    document_kind=kind,
                    document_id=document_id,
                    version=version,
                    existing_digest=existing_digest,
                    received_digest=received_digest,
                    existing_state=existing_state,
                    received_at=ctx.now,
                )
            )
            ctx.db.flush()
    except IntegrityError:
        return  # the same conflicting digest was already recorded
    emit(
        ctx.runtime.health,
        PostingObservation(
            code=ObservationCode.INTAKE_CONFLICT,
            severity=ObservationSeverity.CRITICAL,
            tenant_id=ctx.tenant_id,
            owner=owner,
            key=f"conflict:{owner}:{subject_kind}:{kind}:{document_id}:{version}",
            detail={"subject_kind": subject_kind, "document_kind": kind},
        ),
    )


def _journal_fingerprint(ctx: Ctx, src: Any) -> str:
    """Fact digest the journal under this identity carries (both sides of a
    journal conflict are fact digests, never a mix with the consequence digest)."""
    journal = _journal_by_identity(ctx.db, ctx.tenant_id, src)
    return journal.source_fingerprint if journal is not None else src.fingerprint


def _draft_matches_plan(ctx: Ctx, draft: JournalEntry, plan: Plan) -> bool:
    """A DRAFT under the identity may be posted only if its lines are exactly the
    plan's (account, debit, credit)."""
    have = sorted(
        (str(line.account_id), line.debit, line.credit)
        for line in ctx.db.scalars(
            select(JournalLine).where(
                JournalLine.tenant_id == ctx.tenant_id,
                JournalLine.journal_id == draft.id,
            )
        )
    )
    want = sorted(
        (str(line.account_id), line.debit, line.credit) for line in plan.journal_lines
    )
    return have == want


def _apply(
    ctx: Ctx,
    row: PostingIntakeRow,
    m: PostingConsequenceV1,
    plan: Plan,
    reopen_token: UUID | None,
) -> None:
    if plan.action == "none":
        _settle(row, plan, ctx)
        return
    src = m.source
    identity = SourceIdentity(
        src.owner, src.document_kind, src.document_id, src.version, src.fingerprint
    )
    try:
        with conflict_savepoint(ctx.db):
            if plan.action == "reverse":
                if plan.reverse_journal_id is None or plan.posting_date is None:
                    raise InvalidTransition("reversal plan is incomplete")
                reversal = reverse_journal(
                    ctx.db,
                    scope=ctx.scope,
                    command=ReverseJournal(
                        journal_id=plan.reverse_journal_id,
                        number=journal_number(
                            ctx.settings.journal_prefix, src, reversal=True
                        ),
                        posting_date=plan.posting_date,
                        reason=(
                            f"{src.owner} exact negation "
                            f"{src.document_kind} {src.document_id}"
                        ),
                        approval_reference=(
                            f"posting_negation:{src.owner}@{m.digest[:12]};"
                            f"timing@{(plan.timing_digest or '')[:12]}"
                        ),
                        reversed_by=POSTED_BY,
                        reopen_token=reopen_token,
                    ),
                    idempotency_key=idempotency_key(src, "reverse"),
                    idempotency_expires_at=None,
                    reversed_at=ctx.now,
                )
                journal_id = reversal.id
                plan.approval_reference = reversal.approval_reference
            else:
                existing = _journal_by_identity(ctx.db, ctx.tenant_id, src)
                if existing is not None and (
                    existing.source_fingerprint != src.fingerprint
                    or existing.status is JournalStatus.VOID
                    or (
                        existing.status is JournalStatus.DRAFT
                        and not _draft_matches_plan(ctx, existing, plan)
                    )
                ):
                    # a foreign DRAFT with other lines, or a VOID journal: never
                    # post, never reuse (R2 F9)
                    raise Conflict("journal identity holds content the plan does not")
                if existing is not None and existing.status in (
                    JournalStatus.POSTED,
                    JournalStatus.REVERSED,
                ):
                    plan.adopt = existing
                    journal_id = existing.id
                else:
                    journal = (
                        existing
                        or create_journal(
                            ctx.db,
                            scope=ctx.scope,
                            command=CreateJournal(
                                number=journal_number(ctx.settings.journal_prefix, src),
                                kind=JournalKind.STANDARD,
                                entry_date=plan.entry_date or plan.posting_date,  # type: ignore[arg-type]
                                posting_date=plan.posting_date,  # type: ignore[arg-type]
                                currency_code=m.currency,
                                exchange_rate=Decimal(1),
                                description=plan.description,
                                reference=f"{src.document_kind}:{src.document_id}"[
                                    :255
                                ],
                                source=identity,
                                lines=tuple(plan.journal_lines),
                            ),
                            idempotency_key=idempotency_key(src, "create"),
                            idempotency_expires_at=None,
                            recorded_at=ctx.now,
                        )
                    )
                    posted = post_journal(
                        ctx.db,
                        scope=ctx.scope,
                        journal_id=journal.id,
                        approval_reference=plan.approval_reference or "posting_rules",
                        posted_by=POSTED_BY,
                        idempotency_key=idempotency_key(src, "post"),
                        idempotency_expires_at=None,
                        posted_at=ctx.now,
                        reopen_token=reopen_token,
                    )
                    journal_id = posted.id
    except Conflict:
        _record_conflict(
            ctx,
            owner=row.owner,
            subject_kind="journal",
            kind=row.document_kind,
            document_id=row.document_id,
            version=row.version,
            existing_digest=_journal_fingerprint(ctx, src),
            received_digest=src.fingerprint,
            existing_state="journal",
        )
        _settle(row, _refuse(RefusalReason.INTEGRITY_DIGEST_CONFLICT), ctx)
        return
    except InvalidPeriod:
        _settle(row, _wait(WaitingReason.PERIOD_NOT_OPEN, why="period_changed"), ctx)
        return
    except (InvalidAccount, InvalidDimension):
        _settle(row, _wait(WaitingReason.ACCOUNT_UNMAPPED, why="account_unusable"), ctx)
        return
    except InvalidTransition:
        _settle(
            row, _refuse(RefusalReason.NEGATION_MISMATCH, why="not_reversible"), ctx
        )
        return
    if plan.adopt is not None:
        row.predecessor = "prior_journal"
    _settle(row, plan, ctx, journal_id)


# --------------------------------------------------------------------------
# Public engine
# --------------------------------------------------------------------------


def _result(row: PostingIntakeRow, *, replay: bool = False) -> IntakeResult:
    return IntakeResult(
        state=IntakeState(row.state),
        owner=row.owner,
        document_kind=row.document_kind,
        document_id=row.document_id,
        version=row.version,
        consequence_digest=row.consequence_digest,
        journal_id=row.journal_id,
        waiting_reason=WaitingReason(row.waiting_reason)
        if row.waiting_reason
        else None,
        refusal_reason=RefusalReason(row.refusal_reason)
        if row.refusal_reason
        else None,
        replay=replay,
    )


def evaluate_row(
    ctx: Ctx, row: PostingIntakeRow, *, reopen_token: UUID | None = None
) -> PostingIntakeRow:
    """(Re)evaluate one non-terminal row and write its outcome."""
    if row.state in _TERMINAL or not ctx.is_enabled(row.owner):
        return row  # a disabled owner is never evaluated, by any path (kill switch)
    message = PostingConsequenceV1.from_payload(row.payload)
    plan = plan_consequence(ctx, message, row, ordering=True, reopen_token=reopen_token)
    _apply(ctx, row, message, plan, reopen_token)
    return row


def _row_error(ctx: Ctx, owner: str, key: str, exc: Exception, **detail: str) -> None:
    emit(
        ctx.runtime.health,
        PostingObservation(
            code=ObservationCode.ROW_ERROR,
            severity=ObservationSeverity.CRITICAL,
            tenant_id=ctx.tenant_id,
            owner=owner,
            key=f"row_error:{key}",
            detail={"exception": type(exc).__name__, **detail},
        ),
    )


def evaluate_guarded(ctx: Ctx, row: PostingIntakeRow) -> PostingIntakeRow:
    """Evaluate one row in its own savepoint (R2 F1): an unmapped exception rolls
    back that row only, backs it off and raises ``posting_row_error``; the pass
    carries on with the next row. The failed row stays open, so later rows of its
    partition stay ordered behind it."""
    row_id = row.id
    try:
        with conflict_savepoint(ctx.db):
            evaluate_row(ctx, row)
    except Exception as exc:
        fresh = ctx.db.get(PostingIntakeRow, row_id)
        if fresh is not None:
            ctx.db.refresh(fresh)
            if fresh.state in _OPEN_STATES:
                fresh.attempts = (fresh.attempts or 0) + 1
                fresh.last_attempt_at = ctx.now
                fresh.next_attempt_at = ctx.now + _backoff(fresh.attempts)
                ctx.db.flush()
        _row_error(
            ctx,
            row.owner,
            f"{row.owner}:{row_id}",
            exc,
            document_kind=row.document_kind,
        )
        return fresh or row
    return row


def _new_row(ctx: Ctx, m: PostingConsequenceV1) -> PostingIntakeRow:
    src = m.source
    rev = m.reverses
    row = PostingIntakeRow(
        tenant_id=ctx.tenant_id,
        owner=src.owner,
        document_kind=src.document_kind,
        document_id=src.document_id,
        version=src.version,
        source_fingerprint=src.fingerprint,
        consequence_digest=m.digest,
        partition_key=m.partition_key,
        sequence=list(m.sequence),
        occurred_at=aware(m.occurred_at),
        committed_at=aware(m.committed_at),
        business_date=m.business_date_in(ctx.settings.timezone),
        currency=m.currency,
        minor_units=m.minor_units,
        disposition=m.disposition.value,
        reason_code=m.reason_code,
        reverses_owner=rev.owner if rev else None,
        reverses_document_kind=rev.document_kind if rev else None,
        reverses_document_id=rev.document_id if rev else None,
        reverses_version=rev.version if rev else None,
        exact_negation=m.exact_negation,
        payload=m.to_payload(),
        opening_window_ref=m.opening.window_ref if m.opening else None,
        opening_admission=m.opening.admission.value if m.opening else None,
        state="received",
        received_at=ctx.now,
        state_changed_at=ctx.now,
    )
    return row


def _reevaluate_opening(ctx: Ctx, owner: str, window_ref: str) -> None:
    rows = ctx.db.scalars(
        select(PostingIntakeRow).where(
            PostingIntakeRow.tenant_id == ctx.tenant_id,
            PostingIntakeRow.owner == owner,
            PostingIntakeRow.disposition == "opening",
            PostingIntakeRow.state.in_(_OPEN_STATES),
        )
    )
    for row in sorted(rows, key=lambda r: (r.partition_key, tuple(r.sequence))):
        pair = admission_of(row)
        if pair is not None and pair[0] == window_ref:
            evaluate_guarded(ctx, row)


def receive(
    db: Session, scope: TenantScope, runtime: PostingRuntime, payload: Mapping[str, Any]
) -> IntakeResult:
    """Record one consequence exactly once and drive it forward.

    A malformed payload creates NO row: ``ContractViolation`` goes back to the
    transport (outbox dead-letter or receiver rejection) and a health
    observation is raised. A disabled owner raises ``IntakeNotEnabled`` (the
    producer keeps the fact queued and redelivers).
    """
    try:
        message = PostingConsequenceV1.from_payload(payload)
    except ContractViolation:
        emit(
            runtime.health,
            PostingObservation(
                code=ObservationCode.PAYLOAD_REJECTED,
                severity=ObservationSeverity.WARNING,
                tenant_id=scope.tenant_id,
                owner="",
                key=f"rejected:{scope.tenant_id}",
            ),
        )
        raise
    src = message.source
    if (
        len(src.document_kind) > 80
    ):  # the journal SourceIdentity limit (producer constraint)
        emit(
            runtime.health,
            PostingObservation(
                code=ObservationCode.PAYLOAD_REJECTED,
                severity=ObservationSeverity.WARNING,
                tenant_id=scope.tenant_id,
                owner=src.owner,
                key=f"rejected:{scope.tenant_id}:{src.owner}:document_kind_limit",
                detail={"reason": "document_kind_exceeds_journal_limit"},
            ),
        )
        raise ContractViolation([("$.source.document_kind", "exceeds_journal_limit")])
    # shared: deliveries never block each other, but wait for (and are blocked by)
    # a configuration command, so the enabled check and the row insert below see
    # one consistent configuration (R1b nit f, R2 F5)
    _tenant_lock(db, scope.tenant_id, shared=True)
    runtime.catalogues.get(src.owner)
    if not is_enabled(db, scope.tenant_id, src.owner):
        raise IntakeNotEnabled(f"owner {src.owner!r} is not enabled")
    ctx = make_ctx(db, scope, runtime)
    existing = _row_by_identity(
        db, ctx.tenant_id, src.owner, src.document_kind, src.document_id, src.version
    )
    if existing is not None:
        return _replay(ctx, existing, message)
    row = _new_row(ctx, message)
    try:
        with conflict_savepoint(db):
            db.add(row)
            db.flush()
    except IntegrityError:
        existing = _row_by_identity(
            db,
            ctx.tenant_id,
            src.owner,
            src.document_kind,
            src.document_id,
            src.version,
        )
        if existing is None:
            raise
        return _replay(ctx, existing, message)
    row = evaluate_guarded(ctx, row)
    touch_window_for_row(
        db,
        tenant_id=ctx.tenant_id,
        owner=src.owner,
        occurred_at=message.occurred_at,
        settle_seconds=ctx.settings.settle_seconds,
        now=ctx.now,
        health=runtime.health,
    )
    if message.disposition is Disposition.OPENING and message.opening is not None:
        _after_opening_row(ctx, src.owner, message.opening.window_ref)
    _release_followers(ctx, row)
    return _result(row)


def _after_opening_row(ctx: Ctx, owner: str, window_ref: str) -> None:
    seal = get_seal(ctx.db, ctx.tenant_id, owner, window_ref)
    if seal is None:
        return
    before = seal.state
    refresh_seal(
        db=ctx.db,
        tenant_id=ctx.tenant_id,
        seal=seal,
        now=ctx.now,
        health=ctx.runtime.health,
    )
    if seal.state == "reconciled" and before != "reconciled":
        _reevaluate_opening(ctx, owner, window_ref)


def _release_followers(ctx: Ctx, row: PostingIntakeRow) -> None:
    """A row that just became terminal may release later rows of its partition
    (``predecessor_pending``): re-evaluate them in sequence order."""
    if row.state not in _TERMINAL:
        return
    followers = ctx.db.scalars(
        select(PostingIntakeRow).where(
            PostingIntakeRow.tenant_id == ctx.tenant_id,
            PostingIntakeRow.owner == row.owner,
            PostingIntakeRow.partition_key == row.partition_key,
            PostingIntakeRow.state == "waiting",
            PostingIntakeRow.waiting_reason == WaitingReason.PREDECESSOR_PENDING.value,
        )
    )
    mine = tuple(row.sequence)
    later = sorted(
        (r for r in followers if tuple(r.sequence) > mine),
        key=lambda r: tuple(r.sequence),
    )
    for follower in later:
        follower = evaluate_guarded(ctx, follower)
        if follower.state not in _TERMINAL:
            break


def _replay(
    ctx: Ctx, existing: PostingIntakeRow, message: PostingConsequenceV1
) -> IntakeResult:
    if existing.consequence_digest == message.digest:
        if existing.state not in _TERMINAL:
            existing = evaluate_guarded(ctx, existing)
        return _result(existing, replay=True)
    _record_conflict(
        ctx,
        owner=existing.owner,
        subject_kind="consequence",
        kind=existing.document_kind,
        document_id=existing.document_id,
        version=existing.version,
        existing_digest=existing.consequence_digest,
        received_digest=message.digest,
        existing_state=existing.state,
    )
    if existing.state in _OPEN_STATES:
        _settle(existing, _refuse(RefusalReason.INTEGRITY_DIGEST_CONFLICT), ctx)
    return replace(
        _result(existing, replay=True),
        refusal_reason=RefusalReason.INTEGRITY_DIGEST_CONFLICT,
    )


def retry_due(
    db: Session,
    scope: TenantScope,
    runtime: PostingRuntime,
    *,
    limit: int = RETRY_BATCH,
) -> int:
    """Re-evaluate due non-terminal rows of enabled owners in (partition,
    sequence) order; refresh unreconciled opening seals. Returns the number of
    rows that reached a terminal state in this pass. Idempotent."""
    ctx = make_ctx(db, scope, runtime)
    owners = [o for o in sorted(runtime.catalogues.owners()) if ctx.is_enabled(o)]
    resolved = 0
    if owners:
        # filter enabled owners in SQL: a disabled owner's due rows must not
        # fill the batch and starve everyone else (R2 F6)
        rows = list(
            db.scalars(
                select(PostingIntakeRow)
                .where(
                    PostingIntakeRow.tenant_id == ctx.tenant_id,
                    PostingIntakeRow.owner.in_(owners),
                    PostingIntakeRow.state.in_(_OPEN_STATES),
                    (PostingIntakeRow.next_attempt_at.is_(None))
                    | (PostingIntakeRow.next_attempt_at <= ctx.now),
                )
                .order_by(PostingIntakeRow.occurred_at)
                .limit(limit)
            )
        )
        _pull_opening_seals(ctx)
        for seal in db.scalars(
            select(PostingOpeningSeal).where(
                PostingOpeningSeal.tenant_id == ctx.tenant_id,
                PostingOpeningSeal.owner.in_(owners),
                PostingOpeningSeal.state != "reconciled",
            )
        ):
            _guard_seal(ctx, seal.owner, seal.window_ref)
        for row in sorted(
            rows, key=lambda r: (r.owner, r.partition_key, tuple(r.sequence))
        ):
            if row.state in _TERMINAL:
                continue
            evaluate_guarded(ctx, row)
            if row.state in _TERMINAL:
                resolved += 1
    _stale_sweep(ctx)
    return resolved


def _guard_seal(ctx: Ctx, owner: str, window_ref: str) -> None:
    try:
        with conflict_savepoint(ctx.db):
            _after_opening_row(ctx, owner, window_ref)
    except Exception as exc:
        _row_error(ctx, owner, f"seal:{owner}:{window_ref}", exc, window_ref=window_ref)


def _pull_opening_seals(ctx: Ctx) -> None:
    """Pull the producer's seal statement for every window that has a row
    waiting ``opening_seal_pending`` and no reconciled seal (R1b section 12).
    An unreconciled summary leaves the rows waiting and is observed."""
    if not ctx.runtime.seal_sources:
        return
    wanted: set[tuple[str, str]] = set()
    for row in ctx.db.scalars(
        select(PostingIntakeRow).where(
            PostingIntakeRow.tenant_id == ctx.tenant_id,
            PostingIntakeRow.state == "waiting",
            PostingIntakeRow.waiting_reason == WaitingReason.OPENING_SEAL_PENDING.value,
        )
    ):
        pair = admission_of(row)
        if pair is not None and row.owner in ctx.runtime.seal_sources:
            wanted.add((row.owner, pair[0]))
    for owner, window_ref in sorted(wanted):
        if not ctx.is_enabled(owner):
            continue
        seal = get_seal(ctx.db, ctx.tenant_id, owner, window_ref)
        if seal is not None and seal.state == "reconciled":
            continue
        try:
            with conflict_savepoint(ctx.db):
                value = ctx.runtime.seal_sources[owner](
                    ctx.db, ctx.scope, window_ref=window_ref
                )
                summary = (
                    None
                    if value is None
                    else coerce_seal_summary(value, expected_ref=window_ref)
                )
                if summary is not None:
                    record_opening_seal(
                        ctx.db, ctx.scope, ctx.runtime, owner=owner, seal=summary
                    )
        except SummaryInvalid as exc:
            emit(
                ctx.runtime.health,
                PostingObservation(
                    code=ObservationCode.SUMMARY_INVALID,
                    severity=ObservationSeverity.CRITICAL,
                    tenant_id=ctx.tenant_id,
                    owner=owner,
                    key=f"summary_invalid:seal:{owner}:{window_ref}",
                    detail={"code": exc.code},
                ),
            )
        except Exception as exc:
            _row_error(
                ctx,
                owner,
                f"seal_pull:{owner}:{window_ref}",
                exc,
                window_ref=window_ref,
            )


def _stale_sweep(ctx: Ctx) -> None:
    cutoff = ctx.now - STALE_AFTER
    counts: dict[str, int] = {}
    for owner, changed in ctx.db.execute(
        select(PostingIntakeRow.owner, PostingIntakeRow.state_changed_at).where(
            PostingIntakeRow.tenant_id == ctx.tenant_id,
            PostingIntakeRow.state == "waiting",
        )
    ):
        if aware(changed) < cutoff:
            counts[owner] = counts.get(owner, 0) + 1
    for owner, count in counts.items():
        emit(
            ctx.runtime.health,
            PostingObservation(
                code=ObservationCode.WAITING_STALE,
                severity=ObservationSeverity.WARNING,
                tenant_id=ctx.tenant_id,
                owner=owner,
                key=f"stale:{owner}",
                count=count,
            ),
        )


def preview(
    db: Session, scope: TenantScope, runtime: PostingRuntime, payload: Mapping[str, Any]
) -> PreviewJournal:
    """What ``payload`` WOULD do under today's settings. Writes nothing: no row,
    no journal, no window, no health observation. Ordering against other rows
    and the producer's enabled flag are not part of a preview."""
    message = PostingConsequenceV1.from_payload(payload)
    ctx = make_ctx(db, scope, runtime)
    with db.no_autoflush:
        plan = plan_consequence(ctx, message, None, ordering=False)
        lines = tuple(plan.preview_lines)
        if plan.action == "reverse" and plan.reverse_journal_id is not None:
            lines = _negated_journal_lines(ctx, plan.reverse_journal_id)
    return PreviewJournal(
        state=plan.state,
        entry_date=plan.entry_date,
        posting_date=plan.posting_date,
        lines=lines,
        waiting_reason=plan.waiting,
        refusal_reason=plan.refusal,
        approval_reference=plan.approval_reference,
        transfer_suppressed=plan.transfer_suppressed,
    )


def _negated_journal_lines(ctx: Ctx, journal_id: UUID) -> tuple[PreviewLine, ...]:
    out: list[PreviewLine] = []
    for line in ctx.db.scalars(
        select(JournalLine)
        .where(
            JournalLine.tenant_id == ctx.tenant_id, JournalLine.journal_id == journal_id
        )
        .order_by(JournalLine.line_number)
    ):
        account = ctx.db.get(Account, line.account_id)
        out.append(
            PreviewLine(
                account_id=line.account_id,
                account_code=account.code if account else None,
                debit=line.credit,
                credit=line.debit,
                role="reversal",
                keys=(),
            )
        )
    return tuple(out)


def intake_status(db: Session, scope: TenantScope, *, owner: str) -> IntakeStatus:
    counts: dict[str, int] = {
        str(state): int(total)
        for state, total in db.execute(
            select(PostingIntakeRow.state, func.count())
            .where(
                PostingIntakeRow.tenant_id == scope.tenant_id,
                PostingIntakeRow.owner == owner,
            )
            .group_by(PostingIntakeRow.state)
        )
    }
    oldest = db.scalar(
        select(func.min(PostingIntakeRow.business_date)).where(
            PostingIntakeRow.tenant_id == scope.tenant_id,
            PostingIntakeRow.owner == owner,
            PostingIntakeRow.state.in_(_OPEN_STATES),
        )
    )
    return IntakeStatus(
        owner=owner, counts_by_state=counts, oldest_non_terminal_business_date=oldest
    )


def reconcile_window(
    db: Session,
    scope: TenantScope,
    runtime: PostingRuntime,
    *,
    owner: str,
    summary: WindowSummaryLike,
) -> WindowState:
    summary = coerce_window_summary(summary)
    ctx = make_ctx(db, scope, runtime)
    return _reconcile_window(
        db,
        tenant_id=ctx.tenant_id,
        owner=owner,
        summary=summary,
        settle_seconds=ctx.settings.settle_seconds,
        history_floor=ctx.settings.history_floor,
        now=ctx.now,
        health=runtime.health,
    )


def record_opening_seal(
    db: Session,
    scope: TenantScope,
    runtime: PostingRuntime,
    *,
    owner: str,
    seal: OpeningSealSummaryLike,
) -> WindowState:
    """Record the producer's seal statement and reconcile it with the intake's
    ``pre_seal`` rows (count and chained digest). A reconciled seal releases the
    waiting ``carried`` rows of its window; a different later statement for the
    same window is recorded as a conflict and changes nothing."""
    seal = coerce_seal_summary(seal)  # validated, never trusted by shape
    ctx = make_ctx(db, scope, runtime)
    existing = get_seal(db, ctx.tenant_id, owner, seal.window_ref)
    received = seal_statement_digest(seal)
    if existing is not None:
        if stored_seal_digest(existing) != received:
            _record_conflict(
                ctx,
                owner=owner,
                subject_kind="opening_seal",
                kind="opening_seal",
                document_id=seal.window_ref,
                version="1",
                existing_digest=stored_seal_digest(existing),
                received_digest=received,
                existing_state=existing.state,
            )
            return WindowState(existing.state)
        row = existing
    else:
        row = PostingOpeningSeal(
            tenant_id=ctx.tenant_id,
            owner=owner,
            window_ref=seal.window_ref,
            sealed_at=aware(seal.sealed_at),
            producer_count=seal.pre_seal_count,
            producer_digest=seal.chained_digest,
            held_partition_keys=list(seal.held_partition_keys),
            state="open",
            intake_count=0,
            intake_digest="0" * 64,
            created_at=ctx.now,
            updated_at=ctx.now,
        )
        db.add(row)
        db.flush()
    state = refresh_seal(
        db, tenant_id=ctx.tenant_id, seal=row, now=ctx.now, health=runtime.health
    )
    _reevaluate_opening(ctx, owner, seal.window_ref)
    return state


class PostingEngine:
    """The ``PostingIntake`` Protocol bound to one runtime."""

    def __init__(self, runtime: PostingRuntime) -> None:
        self.runtime = runtime

    def receive(
        self, db: Session, scope: TenantScope, payload: Mapping[str, Any]
    ) -> IntakeResult:
        return receive(db, scope, self.runtime, payload)

    def retry_due(self, db: Session, scope: TenantScope) -> int:
        return retry_due(db, scope, self.runtime)

    def preview(
        self, db: Session, scope: TenantScope, payload: Mapping[str, Any]
    ) -> PreviewJournal:
        return preview(db, scope, self.runtime, payload)

    def intake_status(
        self, db: Session, scope: TenantScope, *, owner: str
    ) -> IntakeStatus:
        return intake_status(db, scope, owner=owner)

    def reconcile_window(
        self, db: Session, scope: TenantScope, *, owner: str, summary: WindowSummaryLike
    ) -> WindowState:
        return reconcile_window(db, scope, self.runtime, owner=owner, summary=summary)

    def record_opening_seal(
        self,
        db: Session,
        scope: TenantScope,
        *,
        owner: str,
        seal: OpeningSealSummaryLike,
    ) -> WindowState:
        return record_opening_seal(db, scope, self.runtime, owner=owner, seal=seal)


def post_in_reopened_period(
    db: Session,
    scope: TenantScope,
    runtime: PostingRuntime,
    *,
    command: PostInReopenedPeriod,
    idempotency_key: str,
    idempotency_expires_at: datetime | None,
) -> IntakeResult:
    """Governed command (design 5.7): post one waiting row into a REOPENED
    period with that period's current reopen token. Idempotent (``execute_once``);
    the actor and a reason digest are written into the journal's approval
    reference. A disabled owner raises ``IntakeNotEnabled``; a wrong token changes
    nothing (the row keeps waiting)."""
    payload = command.fingerprint_payload()
    ctx = make_ctx(db, scope, runtime)
    if not ctx.is_enabled(command.owner):
        raise IntakeNotEnabled(f"owner {command.owner!r} is not enabled")

    def operation(session: Session) -> Mapping[str, object]:
        row = _row_by_identity(
            session,
            ctx.tenant_id,
            command.owner,
            command.document_kind,
            command.document_id,
            command.version,
        )
        if row is None:
            raise InvalidTransition("no such intake row")
        ctx.reopen_note = (
            f"reopen_by={payload['actor']};"
            f"why@{hashlib.sha256(str(payload['reason']).encode()).hexdigest()[:12]}"
        )
        evaluate_row(ctx, row, reopen_token=command.reopen_token)
        return {"row_id": str(row.id)}

    outcome = execute_once(
        db,
        tenant_id=ctx.tenant_id,
        scope="accounting.post_in_reopened_period",
        key=idempotency_key,
        operation=operation,
        fingerprint=fingerprint_of(payload),
        expires_at=idempotency_expires_at,
    )
    row = db.get(PostingIntakeRow, UUID(str(outcome.result["row_id"])))
    if row is None:
        raise InvalidTransition("no such intake row")
    return _result(row)


__all__ = [
    "CURRENCY_EXPONENTS",
    "PostingEngine",
    "currency_exponent",
    "idempotency_key",
    "intake_status",
    "journal_number",
    "post_in_reopened_period",
    "preview",
    "reconcile_window",
    "receive",
    "record_opening_seal",
    "retry_due",
]
