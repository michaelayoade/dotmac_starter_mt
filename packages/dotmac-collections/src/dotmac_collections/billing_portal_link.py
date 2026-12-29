"""Collections, billing and money-flows: what a customer's request in the
portal for a payment arrangement needs, and what the customer sees of the
arrangements agreed. Runs exactly when all three run.

Postpaid only (a prepaid account has no debt), for what is overdue. Agreeing
runs the same command as from a chasing case.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import ROUND_DOWN, Decimal
from typing import Any, Final
from uuid import UUID

from dotmac_billing import account_brief, list_open_receivable_documents
from dotmac_kernel.audit_record import running_job, write_fields
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.display import company_day
from dotmac_kernel.jobs import JobOutcome, JobSpec
from dotmac_kernel.lists import ListContext
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.money import Money, currency
from dotmac_kernel.planes import ModulePlane
from dotmac_kernel.settings_resolver import resolve
from dotmac_money_flows.arrangement_records import (
    PART_DAYS,
    CustomerArrangement,
    portal_open,
)
from dotmac_money_flows.documents import ROAD_POINT
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_collections import PositionReadOk, arrangements_of
from dotmac_collections.agreeing import ArrangementPart, ArrangementRefused
from dotmac_collections.billing_link import (
    DOCUMENT_PREFIX,
    SOURCE_OWNER,
    BillingReceivablesReader,
    account_of_subject,
    agree_on_invoices,
    subject_ref_for,
)
from dotmac_collections.models import PaymentArrangement


@dataclass(frozen=True, slots=True)
class _Overdue:
    invoice_ids: tuple[UUID, ...]
    total: Decimal
    #: The smallest amount of its currency.
    cent: Decimal
    currency: str


def _overdue(
    db: Session, tenant_id: UUID, account_id: UUID, now: datetime
) -> _Overdue | None:
    """What is overdue of invoices billed after use; None: nothing. A prepaid
    invoice is no debt."""
    scope = TenantScope(tenant_id)
    account = account_brief(db, scope=scope, account_id=account_id)
    if account is None:
        return None
    today = company_day(db, tenant_id, now)
    reader = BillingReceivablesReader(db)
    # what a running arrangement already holds is not arranged again
    arranged = {
        ref
        for one in arrangements_of(
            db, scope=scope, subject_ref=subject_ref_for(account_id)
        )
        if one.lifecycle == "accepted"
        for _, ref in one.exposures
    }
    ids: list[UUID] = []
    owed: list[Money] = []
    cursor = None
    while True:
        page = list_open_receivable_documents(
            db,
            scope=scope,
            account=account_id,
            currency=currency(account.currency),
            cursor=cursor,
        )
        for entry in page.entries:
            if entry.due_at is None or company_day(db, tenant_id, entry.due_at) >= (
                today
            ):
                continue
            ref = f"{DOCUMENT_PREFIX}{entry.document_id}"
            if ref in arranged:
                continue
            read = reader.read(
                scope=scope, source_owner=SOURCE_OWNER, exposure_ref=ref, as_of=now
            )
            if not isinstance(read, PositionReadOk):
                raise ArrangementRefused("invoice_not_readable")
            seen = read.position
            if (
                seen.collection_timing == "arrears"
                and seen.collectible_receivable.is_positive
            ):
                ids.append(entry.document_id)
                owed.append(seen.collectible_receivable)
        cursor = page.next_cursor
        if cursor is None:
            break
    if not owed:
        return None
    unit = owed[0].currency
    return _Overdue(
        tuple(ids),
        sum((one.amount for one in owed), Decimal(0)),
        Decimal(1).scaleb(-unit.minor_units),
        unit.code,
    )


def _split(
    owed: _Overdue, number: int, first: date, days: int
) -> tuple[ArrangementPart, ...]:
    """Equal parts ``days`` apart; the last takes what does not divide."""
    each = (owed.total / number).quantize(owed.cent, ROUND_DOWN)
    if each <= 0:
        raise ArrangementRefused("too_many_parts")
    amounts = [each] * (number - 1) + [owed.total - each * (number - 1)]
    return tuple(
        ArrangementPart(first + timedelta(days=days * index), amount)
        for index, amount in enumerate(amounts)
    )


def _said(parts: Sequence[ArrangementPart], code: str) -> str:
    words = "; ".join(
        f"{code} {part.amount:,} on {part.due:%d %B %Y}" for part in parts
    )
    return words[:1000]


#: What a customer reads for a state Collections keeps and no longer runs.
_ENDED: Final = {
    "completed": "Paid in full",
    "defaulted": "Ended: a part was not paid in time",
    "cancelled": "Cancelled",
}


def _show(db: Session, tenant_id: UUID, account_id: UUID, at: datetime) -> None:
    """Bring what the customer sees of one account up to date. Rows are begun
    only while the switch is on; rows already there follow what happened also
    after it is switched off, so "still to pay" doesn't stay for good."""
    begins = portal_open(db, tenant_id)
    scope = TenantScope(tenant_id)
    subject = subject_ref_for(account_id)
    ended = db.execute(
        select(PaymentArrangement.id, PaymentArrangement.lifecycle).where(
            PaymentArrangement.tenant_id == tenant_id,
            PaymentArrangement.subject_ref == subject,
            PaymentArrangement.lifecycle.in_(("defaulted", "cancelled")),
        )
    )
    for key, lifecycle in ended:
        row = db.get(CustomerArrangement, key)
        if row is not None and row.tenant_id == tenant_id:
            write_fields(CustomerArrangement, row, {"standing": _ENDED[lifecycle]})
    account = account_brief(db, scope=scope, account_id=account_id)
    if account is None or account.customer_id is None:
        db.flush()
        return
    for one in arrangements_of(db, scope=scope, subject_ref=subject):
        standing = _ENDED.get(one.lifecycle) or (
            f"Running: {one.currency} {one.remaining:,} still to pay"
        )
        row = db.get(CustomerArrangement, one.arrangement_id)
        if row is None:
            if not begins:
                continue
            parts = [
                ArrangementPart(company_day(db, tenant_id, due), amount)
                for due, amount in one.parts
            ]
            db.add(
                CustomerArrangement(
                    id=one.arrangement_id,
                    tenant_id=tenant_id,
                    customer_id=account.customer_id,
                    parts_said=_said(parts, one.currency),
                    standing=standing,
                    agreed_at=one.accepted_at or at,
                )
            )
        else:
            write_fields(CustomerArrangement, row, {"standing": standing})
    db.flush()


class _Road:
    """Refusals are codes: "" is done."""

    def quote(
        self, ctx: ListContext, account_id: UUID, number: int, first: date
    ) -> tuple[str, str]:
        """``(code, the parts in words)``."""
        code, said, _, _ = self._worked(ctx, account_id, number, first)
        return code, said

    def agree(
        self,
        ctx: ListContext,
        arrangement_id: UUID,
        account_id: UUID,
        number: int,
        first: date,
        shown: str,
    ) -> str:
        """Agree exactly what the customer was shown."""
        code, said, owed, parts = self._worked(ctx, account_id, number, first)
        if code or owed is None or said != shown:
            return "changed"
        try:
            agree_on_invoices(
                ctx,
                arrangement_id=arrangement_id,
                billing_account_id=account_id,
                invoice_ids=owed.invoice_ids,
                parts=parts,
            )
        except ArrangementRefused as error:
            return error.code
        _show(ctx.db, ctx.tenant_id, account_id, ctx.now)
        return ""

    def _worked(
        self, ctx: ListContext, account_id: UUID, number: int, first: date
    ) -> tuple[str, str, _Overdue | None, tuple[ArrangementPart, ...]]:
        db, tenant_id = ctx.db, ctx.tenant_id
        try:
            owed = _overdue(db, tenant_id, account_id, ctx.now)
            if owed is None:
                return "nothing_overdue", "", None, ()
            days = resolve(db, PART_DAYS, tenant_id=tenant_id)
            parts = _split(owed, number, first, days)
        except ArrangementRefused as error:
            return error.code, "", None, ()
        return "", _said(parts, owed.currency), owed, parts


def show_arrangements(sessions: Any, scope: object, context: Any) -> JobOutcome:
    """What customers see follows what Collections keeps: paid, missed, ended
    by staff. One account's fault stays its own."""
    tenant_id = context.tenant_id
    if tenant_id is None or running_job() is None:
        raise RuntimeError("this run is started by the job runner only")
    now = context.scheduled_for
    with sessions.transaction() as db:
        kept = db.scalar(
            select(CustomerArrangement.id)
            .where(CustomerArrangement.tenant_id == tenant_id)
            .limit(1)
        )
        if kept is None and not portal_open(db, tenant_id):
            return JobOutcome()
        subjects = db.scalars(
            select(PaymentArrangement.subject_ref)
            .where(PaymentArrangement.tenant_id == tenant_id)
            .distinct()
        ).all()
    accounts = [found for s in subjects if (found := account_of_subject(s))]
    failed = 0
    codes: set[str] = set()
    for account in accounts:
        try:
            with sessions.transaction() as db:
                _show(db, tenant_id, account, now)
        except Exception as error:  # listed; the next run tries again
            failed += 1
            codes.add(str(getattr(error, "code", type(error).__name__)))
    if accounts and failed == len(accounts):
        raise RuntimeError(f"every account failed: {' '.join(sorted(codes))}")
    return JobOutcome(detail=" ".join(sorted(codes)) or None)


module = ModuleManifest(
    code="collections_billing_portal",
    version="0.1.0",
    joins=("collections", "billing", "money_flows"),
    effects=("none",),
    job_package="dotmac_collections",
    contributions=(
        Contribution(ROAD_POINT, Partner("collections_billing_portal", _Road())),
    ),
    jobs=(
        JobSpec(
            code="show_arrangements",
            handler="dotmac_collections.billing_portal_link:show_arrangements",
            plane=ModulePlane.TENANT,
            interval_seconds=300,
            mode="own_session",
            hard_limit_seconds=3000,
            description="Bring the arrangements customers see up to date.",
        ),
    ),
)

__all__ = ["module"]
