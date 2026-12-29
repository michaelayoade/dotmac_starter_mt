"""Billing with tax: the tax of a charge and of a typed invoice line, and what a
void or credit note takes off the register. Runs exactly when both run; without
it billing answers as its VAT switch says (``documents.taxed_of``) and nothing is
held back as tax.
"""

from __future__ import annotations

from dataclasses import fields, replace
from datetime import date, datetime, time
from hashlib import sha256
from typing import Any
from uuid import UUID

from dotmac_kernel import command_guard
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.display import company_zone, load_display
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.money import Money
from dotmac_kernel.money_checks import MoneyCheck, MoneyRow, register_money_checks
from dotmac_kernel.settings_resolver import resolve
from dotmac_tax import (
    WITHHELD_TABLES,
    TakenPart,
    TaxCommercialSourceV1,
    TaxConflict,
    TaxFact,
    TaxFactV2,
    TaxRuleViolation,
    codes_for_category,
    count_again,
    determine_tax_set_v2,
    jurisdiction_of_codes,
    preview_tax_policy,
    take_back_sale,
    treated_codes,
    withheld_codes,
    withheld_from_us_seen,
)
from sqlalchemy import Date, Text, cast, func, or_, select
from sqlalchemy.orm import Session

from dotmac_billing.account_terms import customer_of_account
from dotmac_billing.documents import (
    TAX_POINT,
    DocumentsRefused,
    Taxed,
    refusing,
    tax_on,
)
from dotmac_billing.errors import BillingRuleViolation
from dotmac_billing.invoice_setup import BASIS, FACT_KIND
from dotmac_billing.queries import (
    INVOICE_TABLES,
    invoices_seen,
    withheld_by_determination,
)
from dotmac_billing.tax_dependency_evidence import (
    InvoiceTaxEvidenceV2,
    TaxCommercialSourceEvidenceV1,
    TaxDeterminationComponentEvidenceV2,
    TaxDeterminationSetEvidenceV2,
)
from dotmac_billing.tax_evidence import TaxDeterminationLineEvidenceV1


def _customer(db: Session, tenant_id: UUID, account_id: UUID) -> UUID:
    found = customer_of_account(db, scope=TenantScope(tenant_id), account_id=account_id)
    if found is None:
        raise BillingRuleViolation(
            "customer_missing", "The billing account names no customer."
        )
    return found


def _tax_fact(
    db: Session,
    tenant_id: UUID,
    category: str,
    amount: Money,
    day: Any,
    *,
    source_ref: str,
    customer_id: UUID | None,
    price_includes_tax: bool,
) -> tuple[TaxFact, frozenset[UUID], str]:
    """The one place the codes of a sale are chosen: the category's, or what the
    customer's own tax treatment of ``day`` takes instead."""
    starts, codes = codes_for_category(
        db, tenant_id=tenant_id, category=category, on=day
    )
    if starts is None:
        raise DocumentsRefused(
            "tax_category_unmapped",
            f"No tax is set for the category {category!r} on {day}.",
        )
    try:
        treated = treated_codes(
            db, tenant_id=tenant_id, customer_id=customer_id, codes=codes, on=day
        )
    except TaxRuleViolation as exc:
        raise DocumentsRefused("tax_treatment", str(exc)) from exc
    usual, codes = codes, treated.codes
    try:
        jurisdiction, country = jurisdiction_of_codes(
            db, tenant_id=tenant_id, codes=codes
        )
    except TaxRuleViolation as exc:
        raise DocumentsRefused("tax_category_unmapped", str(exc)) from exc
    named = sha256("|".join(str(code) for code in codes).encode()).hexdigest()[:12]
    fact = TaxFact(
        jurisdiction_id=jurisdiction,
        occurred_on=day,
        fact_kind=str(resolve(db, FACT_KIND, tenant_id=tenant_id)),
        recognition_basis_code=str(resolve(db, BASIS, tenant_id=tenant_id)),
        transaction_side="output",
        base_amount=amount,
        source_ref=source_ref,
        source_version=f"{day.isoformat()}:{amount.amount}:{named}",
        # which mapping gave the tax; the rule and date are in the determination
        evidence_ref=f"category:{category}:from:{starts.isoformat()}"
        + (f":{treated.evidence}" if treated.evidence else ""),
        supply_category=category,
        counterparty_ref=None if customer_id is None else str(customer_id),
    )
    if (
        price_includes_tax
        and treated.without_usual_tax
        and codes != usual
        and not _preview(
            db, tenant_id, fact, frozenset(codes), price_includes_tax
        ).tax_amount.amount
    ):
        # the price has the usual tax in it: they pay it without that tax
        ordinary, ordinary_codes, _ = _tax_fact(
            db,
            tenant_id,
            category,
            amount,
            day,
            source_ref=source_ref,
            customer_id=None,
            price_includes_tax=price_includes_tax,
        )
        net = _preview(
            db, tenant_id, ordinary, ordinary_codes, price_includes_tax
        ).net_amount
        fact = replace(
            fact,
            base_amount=net,
            source_version=f"{day.isoformat()}:{net.amount}:{named}",
        )
    return fact, frozenset(codes), country


def _priced_as_said(result: Any, price_includes_tax: bool) -> None:
    if result.tax_amount.amount and any(
        component.inclusive is not price_includes_tax for component in result.components
    ):
        raise DocumentsRefused(
            "tax_inclusive_differs",
            "The tax rate and the price disagree on whether tax is included.",
        )


def _preview(
    db: Session,
    tenant_id: UUID,
    fact: TaxFact,
    codes: frozenset[UUID],
    price_includes_tax: bool,
) -> Any:
    """What tax would say, stored nowhere: every refusal of the tax side is
    raised here, before a determination is stored."""
    zone = load_display(db, tenant_id).timezone
    try:
        found = preview_tax_policy(
            db,
            tenant_id=tenant_id,
            fact=fact,
            determined_at=datetime.combine(fact.occurred_on, time(), zone),
            only_codes=codes,
        )
    except (TaxRuleViolation, TaxConflict) as exc:
        raise DocumentsRefused("tax_rule_missing", str(exc)) from exc
    _priced_as_said(found, price_includes_tax)
    return found


def _as(cls: type, source: Any, **given: Any) -> Any:
    """Billing's evidence record from tax's result: the same fields by name."""
    return cls(
        **{
            f.name: given[f.name] if f.name in given else getattr(source, f.name)
            for f in fields(cls)
        }
    )


def _evidence(result: Any) -> Any:
    if result.prior_results or any(c.dependency_components for c in result.components):
        raise DocumentsRefused(
            "tax_on_tax", "A tax worked out on another tax can't be invoiced yet."
        )
    return _as(
        TaxDeterminationSetEvidenceV2,
        result,
        commercial_source=TaxCommercialSourceEvidenceV1(
            result.commercial_source.source_ref,
            result.commercial_source.source_version,
        ),
        prior_results=(),
        components=tuple(
            _as(
                TaxDeterminationComponentEvidenceV2,
                component,
                selected_dependency_policy=None,
                dependency_components=(),
                lines=tuple(
                    _as(TaxDeterminationLineEvidenceV1, line)
                    for line in component.lines
                ),
            )
            for component in result.components
        ),
    )


def _expected_withheld(
    db: Session,
    tenant_id: UUID,
    sale: TaxFact,
    billing_account_id: UUID,
    net: Money,
    at: datetime,
) -> tuple[tuple[Any, ...], tuple[Any, ...]]:
    """(evidence, sources) for the tax the customer is expected to keep back, on
    the amount without VAT. A note only: nothing where none applies or Tax
    can't say, and the invoice is made all the same.

    Tax keeps the classification under the customer, or under the billing
    account where there is no customer."""
    subject = sale.counterparty_ref or str(billing_account_id)
    codes = frozenset(
        withheld_codes(
            db,
            tenant_id=tenant_id,
            jurisdiction_id=sale.jurisdiction_id,
            fact_kind=sale.fact_kind,
            recognition_basis_code=sale.recognition_basis_code,
            customer_ref=subject,
            on=sale.occurred_on,
        )
    )
    if not codes:
        return (), ()
    source_ref = f"{sale.source_ref}:withheld"
    version = f"{sale.occurred_on.isoformat()}:{net.amount}"
    fact = replace(
        sale,
        transaction_side="withheld_from_us",
        counterparty_ref=subject,
        base_amount=net,
        source_ref=source_ref,
        source_version=version,
        evidence_ref="withheld_from_us:classified",
    )
    try:
        seen = preview_tax_policy(
            db, tenant_id=tenant_id, fact=fact, determined_at=at, only_codes=codes
        )
        if not seen.tax_amount.amount > 0:
            return (), ()
        with command_guard.told(db, "tax", "the tax service"):
            result = determine_tax_set_v2(
                db,
                tenant_id=tenant_id,
                fact=TaxFactV2(fact, TaxCommercialSourceV1(source_ref, version)),
                determined_at=at,
                only_codes=codes,
            )
        evidence = _evidence(result)
    except (TaxRuleViolation, TaxConflict, DocumentsRefused):
        return (), ()
    return (
        (InvoiceTaxEvidenceV2("expected_withholding", evidence),),
        (TaxCommercialSourceEvidenceV1(source_ref, version),),
    )


class _Claims:
    """Tax's "tax.withheld": what the recorded claims took off invoices."""

    def withheld(
        self, db: Session, tenant_id: UUID, determination_set_ids: tuple[UUID, ...]
    ) -> dict[UUID, Any]:
        found = withheld_by_determination(
            db,
            scope=TenantScope(tenant_id),
            determination_refs=tuple(str(i) for i in determination_set_ids),
        )
        return {UUID(ref): total for ref, total in found.items()}


class _TaxRegister:
    """Billing's "billing.sale_tax": what a void or credit note takes off."""

    def take(
        self, db: Session, tenant_id: UUID, once_ref: str, day: date, sales: Any
    ) -> None:
        now = db.scalar(select(func.now()))
        for determination, parts in sales:
            with command_guard.told(db, "tax", "the tax service"):
                take_back_sale(
                    db,
                    tenant_id=tenant_id,
                    determination_set_id=determination,
                    once_ref=once_ref,
                    day=day,
                    now=now,
                    parts=None
                    if parts is None
                    else tuple(TakenPart(code, base, tax) for code, base, tax in parts),
                )

    def again(
        self,
        db: Session,
        tenant_id: UUID,
        once_ref: str,
        day: date,
        determinations: Any,
    ) -> None:
        now = db.scalar(select(func.now()))
        for determination in determinations:
            with command_guard.told(db, "tax", "the tax service"):
                count_again(
                    db,
                    tenant_id=tenant_id,
                    determination_set_id=determination,
                    once_ref=once_ref,
                    day=day,
                    now=now,
                )


def _not_stored(at: datetime, expected_of: UUID | None = None) -> Any:
    """Replaced by the asker with the entry's own ``determine``."""
    raise DocumentsRefused("tax_not_set_up", "This tax can't be stored from here.")


class _Taxes:
    """``billing.tax``."""

    def of(
        self,
        db: Session,
        tenant_id: UUID,
        category: str,
        amount: Money,
        day: date,
        *,
        source_ref: str,
        customer_id: UUID | None,
        price_includes_tax: bool,
    ) -> Taxed:
        fact, codes, country = _tax_fact(
            db,
            tenant_id,
            category,
            amount,
            day,
            source_ref=source_ref,
            customer_id=customer_id,
            price_includes_tax=price_includes_tax,
        )
        found = _preview(db, tenant_id, fact, codes, price_includes_tax)
        return Taxed(
            found.net_amount,
            found.tax_amount,
            found.gross_amount,
            country,
            _not_stored,
            (fact, codes, source_ref),
        )

    def determine(
        self,
        db: Session,
        tenant_id: UUID,
        prepared: tuple[TaxFact, frozenset[UUID], str],
        at: datetime,
        expected_of: UUID | None = None,
    ) -> tuple[Money, Money, Money, tuple, tuple]:
        """Stores what ``of`` previewed."""
        fact, codes, source_ref = prepared
        try:
            with command_guard.told(db, "tax", "the tax service"):
                result = determine_tax_set_v2(
                    db,
                    tenant_id=tenant_id,
                    fact=TaxFactV2(
                        fact, TaxCommercialSourceV1(source_ref, fact.source_version)
                    ),
                    determined_at=at,
                    only_codes=codes,
                )
        except (TaxRuleViolation, TaxConflict) as exc:
            raise DocumentsRefused("tax_rule_missing", str(exc)) from exc
        kept, kept_from = (
            ((), ())
            if expected_of is None
            else _expected_withheld(
                db, tenant_id, fact, expected_of, result.net_amount, at
            )
        )
        return (
            result.net_amount,
            result.tax_amount,
            result.gross_amount,
            (InvoiceTaxEvidenceV2("invoice_tax", _evidence(result)), *kept),
            (
                TaxCommercialSourceEvidenceV1(source_ref, fact.source_version),
                *kept_from,
            ),
        )

    def country(
        self, db: Session, tenant_id: UUID, category: str, day: date
    ) -> str | None:
        """``None``: nobody mapped the category."""
        starts, codes = codes_for_category(
            db, tenant_id=tenant_id, category=category, on=day
        )
        if starts is None:
            return None
        return jurisdiction_of_codes(db, tenant_id=tenant_id, codes=codes)[1]


class _LineTax:
    def quote(
        self,
        db: Any,
        tenant_id: UUID,
        *,
        billing_account_id: UUID,
        category: str,
        amount: Money,
        price_includes_tax: bool,
        day: date,
    ) -> tuple[Money, Money, Money]:
        return refusing(
            lambda: tax_on(
                db,
                tenant_id=tenant_id,
                category=category,
                amount=amount,
                price_includes_tax=price_includes_tax,
                day=day,
                billing_account_id=billing_account_id,
            )
        )

    def determine(
        self,
        db: Any,
        tenant_id: UUID,
        *,
        billing_account_id: UUID,
        category: str,
        amount: Money,
        price_includes_tax: bool,
        day: date,
        source_ref: str,
        at: datetime,
        expect_withheld: bool,
    ) -> tuple[Money, Money, Money, tuple[Any, ...], tuple[Any, ...]]:
        def work() -> Any:
            fact, codes, _ = _tax_fact(
                db,
                tenant_id,
                category,
                amount,
                day,
                source_ref=source_ref,
                customer_id=_customer(db, tenant_id, billing_account_id),
                price_includes_tax=price_includes_tax,
            )
            _preview(db, tenant_id, fact, codes, price_includes_tax)
            try:
                with command_guard.told(db, "tax", "the tax service"):
                    result = determine_tax_set_v2(
                        db,
                        tenant_id=tenant_id,
                        fact=TaxFactV2(
                            fact,
                            TaxCommercialSourceV1(source_ref, fact.source_version),
                        ),
                        determined_at=at,
                        only_codes=codes,
                    )
            except (TaxRuleViolation, TaxConflict) as error:
                raise BillingRuleViolation("tax_rule_missing", str(error)) from error
            kept, kept_from = (
                _expected_withheld(
                    db, tenant_id, fact, billing_account_id, result.net_amount, at
                )
                if expect_withheld
                else ((), ())
            )
            return (
                result.net_amount,
                result.tax_amount,
                result.gross_amount,
                (InvoiceTaxEvidenceV2("invoice_tax", _evidence(result)), *kept),
                (
                    TaxCommercialSourceEvidenceV1(source_ref, fact.source_version),
                    *kept_from,
                ),
            )

        return refusing(work)


def _withholding_not_noted(db: Session, tenant_id: UUID) -> tuple[MoneyRow, ...]:
    """One question to the database, of what billing and tax each say."""
    invoice = invoices_seen(tenant_id).subquery()
    kept_back = withheld_from_us_seen(tenant_id).subquery()
    zone = str(company_zone(db, tenant_id))
    day_of_issue = cast(func.timezone(zone, invoice.c.issued_at), Date)
    expected = select(kept_back.c.subject_ref).where(
        kept_back.c.subject_kind == "party",
        kept_back.c.subject_ref
        == cast(
            func.coalesce(invoice.c.customer_id, invoice.c.billing_account_id), Text
        ),
        kept_back.c.effective_from <= day_of_issue,
        or_(
            kept_back.c.effective_to.is_(None),
            kept_back.c.effective_to >= day_of_issue,
        ),
    )
    found = db.execute(
        select(invoice.c.id, invoice.c.issued_at, invoice.c.total).where(
            expected.exists(),
            ~invoice.c.withholding_noted,
            ~invoice.c.voided,
            # a prepaid customer is not asked
            invoice.c.terms_then != "prepaid",
        )
    )
    return tuple(MoneyRow(str(r.id), r.issued_at, r.total) for r in found)


#: Reads Tax's records, so it is there only with this link.
register_money_checks(
    MoneyCheck(
        "billing.withholding_not_noted",
        9,
        "billing",
        "tax.rule.read",
        "The customer keeps tax back and this invoice says none: check the rate "
        "and the customer's classification.",
        rows=_withholding_not_noted,
        tables=(*INVOICE_TABLES, *WITHHELD_TABLES),
        informs=True,
    ),
)


module = ModuleManifest(
    code="billing_tax",
    version="0.1.0",
    joins=("billing", "tax"),
    effects=("none",),
    contributions=(
        Contribution(TAX_POINT, Partner("billing", _Taxes())),
        # the tax of an invoice line somebody types
        Contribution("billing.line_tax", Partner("billing.line_tax", _LineTax())),
        # what a void or credit note takes off the register
        Contribution("billing.sale_tax", Partner("billing", _TaxRegister())),
        # what recorded claims took off the tax of an invoice
        Contribution("tax.withheld", Partner("billing", _Claims())),
    ),
)

__all__ = ["module"]
