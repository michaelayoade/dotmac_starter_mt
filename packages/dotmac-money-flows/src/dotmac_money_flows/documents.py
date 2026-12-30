"""The invoice of a charge: one road for every source of charges. What the paper
says besides the charge is billing's (``dotmac_billing.documents``).

Each value is read on the day the invoice is made and kept on it: the company
from its own page, the customer's name and address, the taxes their category
carries that day (never a guessed or a zero tax), the series, and how to pay.
A missing one refuses with the reason, and the charge waits. What money-flows
may not import is handed to it by the module that owns it."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from typing import Any, Final
from uuid import UUID
from zoneinfo import ZoneInfo

from dotmac_billing import (
    EXEMPT,
    AcceptRatedObligationV3,
    BillingRuleViolation,
    DocumentsRefused,
    DueDateBasisStatus,
    DueDateBasisV1,
    IssueRatedInvoiceV3,
    Numbers,
    PresentationAssetReferenceV1,
    ServicePeriodEvidenceV1,
    ServicePeriodStatus,
    collection_timing_of,
    customer_of_account,
    get_effective_account_terms,
    paid_by,
    parties,
    payment_days_at,
    series_of,
    tax_on,
    taxed_of,
    taxes,
)
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import active_contributions
from dotmac_kernel.display import company_country, company_day, load_display
from dotmac_kernel.money import Money
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_money_flows._service_period import day_span, period_end, prorated
from dotmac_money_flows.charging import (
    CHARGE_SOURCES_POINT,
    ChargeSource,
    ChargeV1,
)
from dotmac_money_flows.contracts import FundedChargePolicyV1

#: Who keeps payment arrangements, for a customer's request in the portal: given
#: by the link with collections and billing. Without it none can be asked for.
ROAD_POINT: Final = "money_flows.arrangement_road"
BANK_ENTRIES_POINT: Final = "money_flows.bank_entries"


def _part_of(db: Session, tenant_id: UUID, charge: ChargeV1, at: datetime) -> Money:
    """The part of the agreed price for the days left of a running period,
    taken once and rounded once; tax is worked out on it like on any amount."""
    zone = load_display(db, tenant_id).timezone
    assert charge.starts_at is not None and charge.ends_at is not None
    # days a pause moved the paid time on are paid for as well
    used = day_span(at, charge.ends_at, zone) + charge.days_moved
    whole = day_span(charge.starts_at, charge.ends_at, zone)
    if used < 1 or whole < 1:
        raise DocumentsRefused("period_over", "The period is over.")
    return prorated(charge.price, used, whole)


def _today(db: Session, tenant_id: UUID) -> tuple[datetime, date]:
    """Now by the database's clock, and the company's day: the day of issue."""
    now = db.scalar(select(func.now()))
    return now, company_day(db, tenant_id, now)


class _Policy:
    def read(self, db: Session, *, scope: TenantScope) -> FundedChargePolicyV1:
        return FundedChargePolicyV1(
            version="company-1",
            billing_timezone=str(load_display(db, scope.tenant_id).timezone),
        )


class _Sources:
    def require_obligation_source(self, code: str) -> str:
        if any(
            isinstance(entry, ChargeSource) and entry.source_kind == code
            for entry in active_contributions(CHARGE_SOURCES_POINT)
        ):
            return "money_flows"
        raise BillingRuleViolation("source_undeclared", "nothing asks such charges")


#: Charged once, so they carry no paid period of their own.
_ONCE: Final = frozenset({"one_off", "usage"})


def after_use_period(charge: ChargeV1, zone: Any) -> tuple[datetime, datetime] | None:
    """The period of something charged once, for an account that pays after use:
    when it was used or bought, else the company's day it was due. A recurring
    charge without a period stays refused."""
    if charge.kind not in _ONCE:
        return None
    if charge.used_in is not None:
        return charge.used_in
    where = ZoneInfo(str(zone))
    day = charge.due_at.astimezone(where).date()
    return (
        datetime.combine(day, time(), where),
        datetime.combine(day + timedelta(days=1), time(), where),
    )


class StandardDocuments:
    """``ChargeDocuments`` from the company's own records and settings."""

    policy = _Policy()
    obligation_sources = _Sources()
    numbering = Numbers()
    #: These invoices expect no tax withheld, so no determination is stored
    #: just to ask whether one would be covered.
    may_withhold = False

    def total(
        self,
        db: Session,
        *,
        scope: TenantScope,
        charge: ChargeV1,
        at: datetime | None = None,
    ) -> Money:
        """With tax, as an invoice made today would say: the whole period, or
        with ``at`` what is due for a period paid for from then."""
        _, day = _today(db, scope.tenant_id)
        amount = charge.price
        running = charge.starts_at is not None and charge.ends_at is not None
        if at is not None and running and charge.key.source_system != "money_flows":
            amount = _part_of(db, scope.tenant_id, charge, at)
        return tax_on(
            db,
            tenant_id=scope.tenant_id,
            category=charge.tax_category,
            amount=amount,
            price_includes_tax=charge.price_includes_tax,
            day=day,
            billing_account_id=charge.billing_account_id,
        )[2]

    def invoice(
        self,
        db: Session,
        *,
        scope: TenantScope,
        charge: ChargeV1,
        issue_at: datetime,
    ) -> IssueRatedInvoiceV3:
        """Dated, taxed and due from the day it is issued; the period it is for
        stays. Every refusal comes before the tax determination is stored."""
        tenant_id = scope.tenant_id
        zone = load_display(db, tenant_id).timezone
        now, _ = _today(db, tenant_id)
        issued = max(now, issue_at)
        day = company_day(db, tenant_id, issued)
        try:
            terms = get_effective_account_terms(
                db, scope=scope, account_id=charge.billing_account_id, at=charge.due_at
            )
        except BillingRuleViolation as exc:
            raise DocumentsRefused(
                "terms_missing", "The billing account has no payment terms."
            ) from exc
        prepaid = terms.contract_type.value == "prepaid"
        key = charge.key
        used_days = charge.period_fixed or key.source_system == "money_flows"

        # the period, and the part of the price it is for
        amount = charge.price
        if not prepaid or used_days:
            found_period = (charge.starts_at, charge.ends_at)
            if found_period == (None, None) and not prepaid:
                found_period = after_use_period(charge, zone) or found_period
            if found_period[0] is None or found_period[1] is None:
                raise DocumentsRefused("period_missing", "The charge has no period.")
            starts, ends = found_period
        else:
            starts = issue_at
            if charge.starts_at is None or charge.ends_at is None:
                found = period_end(issue_at, terms.period.value, zone)
                if found is None:
                    raise DocumentsRefused(
                        "period_unknown", "The account's period is not known."
                    )
                ends = found
            else:  # the rest of a running period
                ends = charge.ends_at + timedelta(days=charge.days_moved)
                amount = _part_of(db, tenant_id, charge, issue_at)

        customer_id = customer_of_account(
            db, scope=scope, account_id=charge.billing_account_id
        )
        if customer_id is None:
            raise DocumentsRefused(
                "customer_missing", "The billing account names no customer."
            )
        source_ref = (
            f"money_flows.charge:{key.source_system}:{key.source_kind}:"
            f"{key.source_fact_id}:{key.source_fact_version}"
        )
        expected = taxed_of(
            db,
            tenant_id,
            charge.tax_category,
            amount,
            day,
            source_ref=source_ref,
            customer_id=customer_id,
            price_includes_tax=charge.price_includes_tax,
        )
        if charge.agreed_total is not None and (expected.gross != charge.agreed_total):
            raise DocumentsRefused(
                "total_differs",
                f"Tax gives {expected.gross.amount}, not the "
                f"{charge.agreed_total.amount} agreed.",
            )

        seller_snapshot, customer_snapshot = parties(
            db,
            tenant_id,
            customer_id,
            taxed=expected.tax.amount > 0,
            country=company_country(db, tenant_id) or expected.country,
        )
        paying = paid_by(db, tenant_id, charge.price.currency.code, prepaid=prepaid)
        series = series_of(db, tenant_id)
        days = 0
        if not prepaid:
            days = payment_days_at(
                db, scope=scope, account_id=charge.billing_account_id, at=charge.due_at
            )
        due_at = issued + timedelta(days=days)
        # the last thing: everything that can be refused already was
        net, tax, gross, evidence, sources = expected.determine(
            issued,  # a prepaid customer pays the whole amount
            None if prepaid else charge.billing_account_id,
        )
        return IssueRatedInvoiceV3(
            obligation=AcceptRatedObligationV3(
                scope=scope,
                billing_account_id=charge.billing_account_id,
                contract_line_ref=charge.contract_line_ref,
                contract_version=charge.contract_version,
                charge_component=charge.kind,
                source_system=key.source_system,
                source_kind=key.source_kind,
                source_fact_id=key.source_fact_id,
                source_fact_version=key.source_fact_version,
                subject_ref=charge.contract_line_ref,
                service_ref=charge.service_ref,
                service_period=ServicePeriodEvidenceV1(
                    ServicePeriodStatus.VERIFIED, starts, ends
                ),
                collection_timing=collection_timing_of(terms),
                pre_tax_amount=net,
                tax_amount=tax,
                total_amount=gross,
                rated_at=issued,
                price_version_id=charge.price_version_id,
                exempt=charge.tax_category == EXEMPT or taxes() is None,
                tax_evidence=evidence,
                commercial_sources=sources,
            ),
            description=charge.description,
            unit_code="unit",
            seller_snapshot=seller_snapshot,
            customer_snapshot=customer_snapshot,
            payment_instructions=paying,
            brand_asset=PresentationAssetReferenceV1.none(),
            locale="en",
            timezone=str(zone),
            document_profile_code="standard",
            document_profile_version="1",
            series_code=series,
            reference_date=day,
            due_at=due_at,
            due_date_basis=DueDateBasisV1(
                DueDateBasisStatus.VERIFIED,
                source_authority="billing.account_terms",
                evidence_ref=f"payment_days:{days}",
                payment_terms_code="days",
                payment_terms_version=str(days),
                issued_at=issued,
                effective_at=due_at,
                timezone=str(zone),
                derivation_policy="issue_plus_days",
                derivation_version="1",
            ),
            actor_ref="module:money_flows",
            correlation_id=source_ref,
        )


__all__ = ["BANK_ENTRIES_POINT", "ROAD_POINT", "StandardDocuments"]
