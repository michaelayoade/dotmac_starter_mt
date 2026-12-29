"""Collections with billing: what is owed, the arrangements and the money that
pays their instalments. Runs exactly when both run.

The instalments are followed in the save that settles the money, when whoever
settles it calls ``billing.money_on_account``; a run of its own follows
what was put on an invoice or taken back by hand.

What is owed is read from billing by one mapping, ``BillingReceivablesReader``
(stateless; billing keeps the money and the due date, collections keeps the
decision). Fail closed: an account that pays ahead is never chased
(``not_postpaid``), missing terms block the item (``account_terms_missing``), an
unverified due date carries no ``due_at``. The subject is the billing account,
``billing-account:{uuid}``, also the key of every collection hold.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Final
from uuid import UUID, uuid5

from dotmac_billing import (
    BillingError,
    BillingRuleViolation,
    DueDateBasisStatus,
    ReceivableExposureV1,
    ReceivableExposureV2,
    account_brief,
    account_briefs,
    document_brief,
    free_money,
    get_document_exposure,
    get_effective_account_terms,
    invoices_kept_from_customer,
    list_open_receivable_documents,
    money_on_invoice,
    withholding_waiting,
)
from dotmac_kernel.app_keys import last_restore, outside_paused
from dotmac_kernel.audit_record import running_job
from dotmac_kernel.cache import Scope, TenantScope
from dotmac_kernel.contributions import Contribution, Follower, Partner
from dotmac_kernel.idempotency import fingerprint_of
from dotmac_kernel.jobs import JobOutcome, JobSpec
from dotmac_kernel.lists import ListContext
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.money import Money, currency
from dotmac_kernel.planes import ModulePlane
from dotmac_kernel.settings_resolver import resolve
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_collections import (
    ArrangementSettlementReceiptV1,
    ArrangementStandingV1,
    PaymentArrangementService,
    PositionAuthorityMismatch,
    PositionReadOk,
    PositionUnavailable,
    PositionUnknown,
    ReceivableObservationV1,
    ReceivablesReadResult,
    arrangement_subjects,
    arrangements_of,
    chasing,
    chasing_job,
)
from dotmac_collections.agreeing import (
    ArrangementPart,
    ArrangementRefused,
    agree_arrangement,
    can_arrange,
    end_arrangement,
    keep_arrangements,
    release_pause,
)
from dotmac_collections.chasing_models import ChasingCase
from dotmac_collections.settings import GRACE_DAYS

#: What whoever puts money on an account calls, in the same save, with
#: ``(db, tenant_id, account_id, at)``.
MONEY_ON_ACCOUNT: Final = "billing.money_on_account"
_LOG: Final = logging.getLogger(__name__)

SOURCE_OWNER = "dotmac-billing"
SUBJECT_PREFIX = "billing-account:"
DOCUMENT_PREFIX = "document:"
_OPEN_STATES = ("open", "partially_resolved")
_PAYS_LATER = "postpaid"
_TERMS_MISSING = "billing.terms_default_missing"
_NOT_FOUND = "billing.not_found"  # Billing prefixes its stable error codes


def subject_ref_for(billing_account_id: UUID) -> str:
    """The one subject convention shared with every collection hold."""

    return f"{SUBJECT_PREFIX}{billing_account_id}"


def account_of_subject(subject_ref: str) -> UUID | None:
    prefix, found, identity = subject_ref.partition(SUBJECT_PREFIX)
    if prefix or not found:
        return None
    try:
        return UUID(identity)
    except ValueError:
        return None


def _document_id(exposure_ref: str) -> UUID | None:
    prefix, separator, identity = exposure_ref.partition(":")
    if prefix != DOCUMENT_PREFIX.rstrip(":") or not separator:
        return None
    try:
        return UUID(identity)
    except ValueError:
        return None


def _chased(db: Session, scope: Any, document_id: UUID, open_: Money) -> Money:
    """``open_`` less the tax the customer is expected to keep back: that part
    is settled with their certificate and is never chased."""
    waits = withholding_waiting(db, scope=scope, document_id=document_id)
    return Money.of(max(open_.amount - waits, Decimal(0)), open_.currency)


@dataclass(frozen=True, slots=True)
class BillingReceivablesReader:
    """Implements Collections' ``ReceivablesReader`` over one caller session."""

    db: Session
    reason_code: str = "invoice_overdue"
    # The first instant Billing holds account terms (the flip), entered at ship time.
    # Terms cannot be back-dated, so an item issued or due before it is read at the
    # floor instead of failing for ever.
    terms_floor_at: datetime | None = None

    def read(
        self,
        *,
        scope: Scope,
        source_owner: str,
        exposure_ref: str,
        as_of: datetime,
    ) -> ReceivablesReadResult:
        del as_of  # Collections applies the instant; Billing's fact is as sealed.
        if not self.reason_code.strip():
            raise ValueError("reason_code is required")
        floor = self.terms_floor_at
        if floor is not None and (floor.tzinfo is None or floor.utcoffset() is None):
            # A deploy-time input error, refused before any Billing read, not data.
            raise ValueError("terms_floor_at must be timezone-aware")
        if not isinstance(scope, TenantScope):
            raise TypeError("collections requires a TenantScope")
        if source_owner != SOURCE_OWNER:
            return PositionAuthorityMismatch(SOURCE_OWNER, source_owner)
        document_id = _document_id(exposure_ref)
        if document_id is None:
            return PositionUnknown(source_owner, exposure_ref)
        try:
            exposure = get_document_exposure(
                self.db, scope=scope, document_id=document_id
            )
        except BillingRuleViolation as exc:
            if exc.code == _NOT_FOUND:
                return PositionUnknown(source_owner, exposure_ref)
            raise
        return self._observe(scope, exposure)

    def _terms(self, scope: TenantScope, account_id: UUID, at: datetime) -> Any | None:
        """The account terms at ``at`` (not before the floor); None if none exist."""

        if self.terms_floor_at is not None:
            at = max(at, self.terms_floor_at)
        try:
            return get_effective_account_terms(
                self.db, scope=scope, account_id=account_id, at=at
            )
        except BillingRuleViolation as exc:
            if exc.code == _TERMS_MISSING:
                return None
            raise

    def _observe(
        self, scope: TenantScope, exposure: ReceivableExposureV1 | ReceivableExposureV2
    ) -> PositionReadOk | PositionUnavailable:
        if isinstance(exposure, ReceivableExposureV2):
            evidence = exposure.collection
            verified = evidence.status == "verified"
            basis = evidence.due_date_basis
            service_ref = evidence.service_ref
            timing = evidence.collection_timing or "arrears"
            period = evidence.service_period
            due_at = evidence.due_at if verified else None
            status = basis.status.value if verified else "unknown_unverified"
        else:
            basis = exposure.due_date_basis
            service_ref = exposure.service_ref
            timing = exposure.collection_timing
            period = exposure.service_period
            due_at = exposure.due_at
            status = basis.status.value
        account_id = exposure.billing_account_id
        hold_from = None
        document_id = _document_id(exposure.exposure_ref)
        asked = (
            exposure.collectible_receivable
            if document_id is None
            else _chased(self.db, scope, document_id, exposure.collectible_receivable)
        )
        live = exposure.financial_state in _OPEN_STATES and asked.is_positive
        if live and status == DueDateBasisStatus.VERIFIED.value and due_at is not None:
            if basis.issued_at is None:
                return PositionUnavailable("issue_instant_unknown", None)
            at_issue = self._terms(scope, account_id, basis.issued_at)
            if at_issue is None:
                return PositionUnavailable("account_terms_missing", None)
            if at_issue.contract_type.value != _PAYS_LATER:
                return PositionUnavailable("not_postpaid", None)
            at_due = self._terms(scope, account_id, due_at)
            if at_due is None:
                return PositionUnavailable("account_terms_missing", None)
            hold_from = due_at + at_due.postpaid_grace.value
        return PositionReadOk(
            ReceivableObservationV1(
                scope=scope,
                source_owner=exposure.source_owner,
                exposure_ref=exposure.exposure_ref,
                source_version=exposure.source_version,
                state_fingerprint=exposure.state_fingerprint,
                subject_ref=subject_ref_for(account_id),
                service_ref=service_ref,
                collection_timing=timing,
                reason_code=self.reason_code,
                collectible_receivable=asked,
                service_period_status=period.status.value,
                service_period_starts_at=period.starts_at,
                service_period_ends_at=period.ends_at,
                due_at=due_at,
                due_date_status=status,  # type: ignore[arg-type]
                financial_state=exposure.financial_state,
                source_authority=exposure.source_authority,
                projection_mode=exposure.projection_mode,
                completeness=exposure.completeness,
                completeness_reason_code=exposure.completeness_reason_code,
                observed_at=exposure.observed_at,
                access_hold_from=hold_from,
            )
        )


def follow_instalments(
    db: Session, *, scope: TenantScope, billing_account_id: UUID, at: datetime
) -> int:
    """Bring one account's arrangements up to what its invoices have been paid.
    Returns how many receipts were recorded or reversed."""
    changed = 0
    subject = subject_ref_for(billing_account_id)
    for arrangement in arrangements_of(db, scope=scope, subject_ref=subject):
        changed += _follow(db, scope, arrangement, at)
    return changed


def _follow(
    db: Session,
    scope: TenantScope,
    arrangement: ArrangementStandingV1,
    at: datetime,
) -> int:
    paying: dict[str, Money] = {}
    for owner, ref in arrangement.exposures:
        if owner != SOURCE_OWNER or not ref.startswith(DOCUMENT_PREFIX):
            continue
        invoice_id = UUID(ref.removeprefix(DOCUMENT_PREFIX))
        for money in money_on_invoice(db, scope=scope, invoice_id=invoice_id):
            if money.applied_at >= arrangement.accepted_at:
                part = f"{money.allocation_id}:{money.amount.amount.normalize():f}"
                paying[part] = money.amount
    ours = {ref for owner, ref in arrangement.standing if owner == SOURCE_OWNER}
    changed = 0
    remaining = arrangement.remaining
    for ref in sorted(ours - set(paying)):
        PaymentArrangementService.reverse_settlement(
            db,
            scope=scope,
            arrangement_id=arrangement.arrangement_id,
            source_owner=SOURCE_OWNER,
            settlement_ref=ref,
            evidence_ref=f"allocation:{ref}",
            reversed_at=at,
        )
        changed += 1
    if changed:
        remaining = next(
            a.remaining
            for a in arrangements_of(
                db, scope=scope, subject_ref=arrangement.subject_ref
            )
            if a.arrangement_id == arrangement.arrangement_id
        )
    seen = {ref for owner, ref in arrangement.recorded if owner == SOURCE_OWNER}
    for ref, amount in paying.items():
        if ref in seen or remaining <= 0:
            continue
        counted = min(amount.amount, remaining)
        PaymentArrangementService.record_settlement(
            db,
            ArrangementSettlementReceiptV1(
                uuid5(arrangement.arrangement_id, ref),
                scope,
                arrangement.arrangement_id,
                SOURCE_OWNER,
                ref,
                1,
                fingerprint_of({"allocation": ref}),
                Money(counted, amount.currency),
                at,
            ),
        )
        remaining -= counted
        changed += 1
    return changed


def _terms(db: Session, tenant_id: UUID, account_id: UUID, at: datetime) -> Any:
    try:
        return get_effective_account_terms(
            db, scope=TenantScope(tenant_id), account_id=account_id, at=at
        )
    except BillingError:
        return None


def _owes_later(db: Session, tenant_id: UUID, account_id: UUID, at: datetime) -> bool:
    terms = _terms(db, tenant_id, account_id, at)
    return terms is not None and terms.contract_type.value == "postpaid"


def _grace_days(
    db: Session, tenant_id: UUID, account_id: UUID, due_at: datetime
) -> int | None:
    terms = _terms(db, tenant_id, account_id, due_at)
    if terms is None:
        return None
    return -(-int(terms.postpaid_grace.value.total_seconds()) // 86400)


class _Debts:
    def accounts(self, db: Session, tenant_id: UUID) -> Sequence[UUID]:
        return [a.id for a in account_briefs(db, scope=TenantScope(tenant_id))]

    def of_account(
        self, db: Session, tenant_id: UUID, account_id: UUID, now: datetime
    ) -> list[dict[str, Any]]:
        account = account_brief(db, scope=TenantScope(tenant_id), account_id=account_id)
        if account is None:
            return []
        if not _owes_later(db, tenant_id, account_id, now):
            return []  # an account that pays ahead never owes anything here
        # from before a gift that hides them: not the new customer's to hear of
        kept = invoices_kept_from_customer(db, tenant_id, account_id)
        found: list[dict[str, Any]] = []
        unused = free_money(db, scope=TenantScope(tenant_id), account_id=account_id)
        cursor = None
        while True:
            page = list_open_receivable_documents(
                db,
                scope=TenantScope(tenant_id),
                account=account_id,
                currency=currency(account.currency),
                cursor=cursor,
            )
            for entry in page.entries:
                if entry.due_at is None or entry.due_at_basis.value != "verified":
                    continue
                if entry.document_id in kept:
                    continue
                if not _owes_later(db, tenant_id, account_id, entry.issued_at):
                    continue
                document = document_brief(
                    db, scope=TenantScope(tenant_id), document_id=entry.document_id
                )
                owed = _chased(
                    db,
                    TenantScope(tenant_id),
                    entry.document_id,
                    entry.collectible_receivable,
                )
                if not owed.is_positive:
                    continue
                found.append(
                    {
                        "source_owner": SOURCE_OWNER,
                        "ref": f"{DOCUMENT_PREFIX}{entry.document_id}",
                        "invoice_id": entry.document_id,
                        "number": (document and document.number) or "",
                        "account_id": account_id,
                        "account_label": account.external_ref,
                        "subject_ref": subject_ref_for(account_id),
                        "due_at": entry.due_at,
                        "owed": f"{owed.currency.code} {owed.amount}",
                        "amount": owed.amount,
                        "currency": owed.currency.code,
                        "on_account": unused.quantize(owed.amount),
                        "grace_days": _grace_days(
                            db, tenant_id, account_id, entry.due_at
                        ),
                        "customer_id": account.customer_id,
                    }
                )
            cursor = page.next_cursor
            if cursor is None:
                return found

    def invoice(
        self, db: Session, tenant_id: UUID, invoice_id: UUID, now: datetime
    ) -> dict[str, Any] | None:
        document = document_brief(
            db, scope=TenantScope(tenant_id), document_id=invoice_id
        )
        if document is None:
            return None
        said = self.of_account(db, tenant_id, document.account_id, now)
        return next((d for d in said if d["invoice_id"] == invoice_id), None)


def agree_on_invoices(
    ctx: ListContext,
    *,
    arrangement_id: UUID,
    billing_account_id: UUID,
    invoice_ids: Sequence[UUID],
    parts: Sequence[ArrangementPart],
) -> UUID:
    """An account's open invoices in parts. The caller commits."""
    return agree_arrangement(
        ctx,
        arrangement_id=arrangement_id,
        subject_ref=subject_ref_for(billing_account_id),
        reader=BillingReceivablesReader(ctx.db),
        source_owner=SOURCE_OWNER,
        exposure_refs=[f"{DOCUMENT_PREFIX}{found}" for found in invoice_ids],
        parts=parts,
    )


class _Arrangements:
    def offered(self, db: Session, tenant_id: UUID) -> bool:
        return can_arrange(db, tenant_id)

    def late_days(self, db: Session, tenant_id: UUID) -> int:
        return int(resolve(db, GRACE_DAYS, tenant_id=tenant_id))

    def agree(
        self,
        ctx: ListContext,
        arrangement_id: UUID,
        account_id: UUID,
        invoice_ids: Sequence[UUID],
        parts: Sequence[tuple[date, Decimal]],
    ) -> str:
        try:
            agree_on_invoices(
                ctx,
                arrangement_id=arrangement_id,
                billing_account_id=account_id,
                invoice_ids=invoice_ids,
                parts=[ArrangementPart(due, amount) for due, amount in parts],
            )
        except ArrangementRefused as error:
            return error.code
        return ""

    def end(self, ctx: ListContext, arrangement_id: UUID, subject_ref: str) -> str:
        account_id = account_of_subject(subject_ref)
        if account_id is None:
            return "another_owner"
        try:
            end_arrangement(ctx, arrangement_id=arrangement_id, subject_ref=subject_ref)
        except ArrangementRefused as error:
            return error.code
        return ""

    def release(
        self,
        db: Session,
        tenant_id: UUID,
        arrangement_id: UUID,
        subject_ref: str,
        now: datetime,
    ) -> None:
        release_pause(
            db,
            TenantScope(tenant_id),
            subject_ref,
            arrangement_id,
            "payment_bounced",
            "chasing",
            now,
        )


class _Tied:
    """What ties a billing account to the customer it was given to."""

    def holds(
        self, db: Session, tenant_id: UUID, billing_account_id: UUID
    ) -> tuple[str, ...]:
        return ()  # nothing here keeps an account from being closed

    def tied(
        self, db: Session, tenant_id: UUID, billing_account_id: UUID
    ) -> tuple[str, ...]:
        said = []
        if subject_ref_for(billing_account_id) in arrangement_subjects(
            db, scope=TenantScope(tenant_id)
        ):
            said.append("an arrangement to pay in parts was agreed")
        case = ChasingCase
        if db.scalar(
            select(case.id)
            .where(
                case.tenant_id == tenant_id,
                case.account_id == billing_account_id,
                case.closed_on.is_(None),
            )
            .limit(1)
        ):
            said.append("a collections case is open")
        return tuple(said)


def _money_on_account(
    db: Session, tenant_id: UUID, account_id: UUID, at: datetime
) -> None:
    follow_instalments(
        db, scope=TenantScope(tenant_id), billing_account_id=account_id, at=at
    )
    _look_at_the_stop(db, tenant_id, account_id)


def _look_at_the_stop(db: Session, tenant_id: UUID, account_id: UUID) -> None:
    """Money came in on a stopped account: its case is looked at now, so that
    the service is back without waiting for the next run."""
    case = chasing.open_case(db, tenant_id, account_id)
    if case is None or case.stopped_at is None:
        return
    try:
        with db.begin_nested():
            chasing.chase_account(
                db,
                tenant_id,
                account_id,
                chasing_job._now(db),
                chasing.late_days(db, tenant_id),
                [],
            )
    except Exception:  # the money stays booked; the next run looks again
        _LOG.exception("a stopped account was not looked at after its payment")


def follow_arrangements(sessions: Any, scope: object, context: Any) -> JobOutcome:
    """Record what was paid and taken back, then end what was not kept. One
    account's fault stays its own."""
    tenant_id = context.tenant_id
    job = running_job()
    if tenant_id is None or job is None:
        raise RuntimeError("this run is started by the job runner only")
    now = context.scheduled_for
    tenant = TenantScope(tenant_id)
    with sessions.transaction() as db:
        # restored: nothing is called missed before the payments of the lost
        # hours are read back (D-1629)
        if outside_paused(db):
            return JobOutcome(detail="outside_paused", counters={})
        arranged = [
            (subject, account)
            for subject in arrangement_subjects(db, scope=tenant)
            if (account := account_of_subject(subject)) is not None
        ]
        # D-1666: what was paid is followed, but no part is called missed while
        # the payments of the lost hours are read back
        restore = last_restore(db)
        waiting = restore is not None and chasing.reading_back(
            db, tenant_id, restore, chasing_job._now(db)
        )
    counted = {"instalments": 0, "instalments_ended": 0, "failed": 0}
    codes: set[str] = set()
    for subject, account in arranged:
        try:
            with sessions.transaction() as db:
                counted["instalments"] += follow_instalments(
                    db, scope=tenant, billing_account_id=account, at=now
                )
                counted["instalments_ended"] += keep_arrangements(
                    db,
                    scope=tenant,
                    subject_ref=subject,
                    actor_ref=job,
                    at=now,
                    end_missed=not waiting,
                )
        except Exception as error:  # listed; the next run tries again
            counted["failed"] += 1
            codes.add(str(getattr(error, "code", type(error).__name__)))
    if arranged and counted["failed"] == len(arranged):
        raise RuntimeError(f"every account failed: {' '.join(sorted(codes))}")
    return JobOutcome(detail=" ".join(sorted(codes)) or None, counters=counted)


module = ModuleManifest(
    code="collections_billing",
    version="0.1.0",
    joins=("collections", "billing"),
    effects=("none",),
    job_package="dotmac_collections",
    followers=(Follower(MONEY_ON_ACCOUNT, _money_on_account),),
    contributions=(
        Contribution("billing.account_holds", Partner("collections", _Tied())),
        Contribution(chasing.DEBTS_POINT, Partner("collections_billing", _Debts())),
        Contribution(
            chasing.ARRANGEMENTS_POINT,
            Partner("collections_billing", _Arrangements()),
        ),
    ),
    jobs=(
        JobSpec(
            code="follow_arrangements",
            pausable=False,  # as the run it was part of
            handler="dotmac_collections.billing_link:follow_arrangements",
            plane=ModulePlane.TENANT,
            interval_seconds=300,
            mode="own_session",
            hard_limit_seconds=3000,
            description="Follow payment arrangements: what was paid and missed.",
        ),
    ),
)

__all__ = [
    "DOCUMENT_PREFIX",
    "MONEY_ON_ACCOUNT",
    "SOURCE_OWNER",
    "SUBJECT_PREFIX",
    "BillingReceivablesReader",
    "account_of_subject",
    "agree_on_invoices",
    "follow_instalments",
    "module",
    "subject_ref_for",
]
