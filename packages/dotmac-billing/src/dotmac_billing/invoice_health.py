"""On the health page: what an invoice needs of the company, said before a run
finds it missing."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any
from uuid import UUID

from dotmac_kernel.app_health import (
    NOT_WORKING,
    UNKNOWN,
    WORKING,
    HealthContext,
    HealthLine,
    HealthSection,
)
from dotmac_kernel.lists import ListContext
from dotmac_kernel.module_choice import on_switching_on
from dotmac_kernel.settings_resolver import resolve, upsert_by_key
from dotmac_kernel.waiting import MINE, MyTeam, WorkItem, WorkRows
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_billing.documents import (
    SELLER_POINT,
    VAT_UNANSWERED,
    DocumentsRefused,
    partner,
    taxes,
)
from dotmac_billing.invoice_setup import CHARGES_VAT, SETUP_CHANGE, InvoicePayment


def missing_details(db: Session, tenant_id: UUID) -> str:
    """What of the company an invoice can't be made without; "" when nothing."""
    try:
        seller = partner(SELLER_POINT, "No module says who the company is.")
    except DocumentsRefused:
        return "who the company is"
    said = seller.details(db, tenant_id)
    if said is None:
        return "the company's legal name and address"
    charges = taxes() is not None or resolve(db, CHARGES_VAT, tenant_id=tenant_id)
    if not said["tax_number"] and charges:
        return "the company's tax number"
    return ""


def vat_unanswered(db: Session, tenant_id: UUID) -> bool:
    """No tax module answers and the company still says it charges VAT: every
    invoice would be refused (``documents.untaxed``)."""
    return taxes() is None and bool(resolve(db, CHARGES_VAT, tenant_id=tenant_id))


def _charges_vat_again(
    db: Session, tenant_id: UUID, codes: frozenset[str], at: datetime, by: str
) -> None:
    """In the press that switches Tax on, "the company charges VAT" goes back to
    on: it was switched off for a company without Tax, and left off it would
    exempt every invoice once Tax is switched off again."""
    if "tax" not in codes or resolve(db, CHARGES_VAT, tenant_id=tenant_id):
        return
    upsert_by_key(db, CHARGES_VAT.domain, CHARGES_VAT.key, True, tenant_id=tenant_id)


on_switching_on(_charges_vat_again)


def _ask_about_vat(
    ctx: ListContext, view: str, holds: Callable[[Any], bool], team: MyTeam
) -> list[WorkItem]:
    """Said before the first invoice, not first at its press."""
    if view != MINE or not vat_unanswered(ctx.db, ctx.tenant_id):
        return []
    return [
        WorkItem(
            source=VAT_ASKED.code,
            record_id=VAT_ASKED.code,
            title=f"No invoice can be issued yet. {VAT_UNANSWERED}",
            kind="Invoices",
            held=view,
        )
    ]


VAT_ASKED = WorkRows("billing.vat_unanswered", _ask_about_vat, right=SETUP_CHANGE)


def _company(context: HealthContext) -> list[HealthLine]:
    if context.tenant_id is None:
        return []
    try:
        seller = partner(SELLER_POINT, "No module says who the company is.")
    except DocumentsRefused:
        return []
    said = seller.details(context.db, context.tenant_id)
    if said is None:
        unanswered = vat_unanswered(context.db, context.tenant_id)
        return [
            *([HealthLine("VAT", VAT_UNANSWERED, NOT_WORKING)] if unanswered else []),
            HealthLine(
                "Company name and address",
                "Missing: set them on the Organisation page before invoicing",
                NOT_WORKING,
            ),
        ]
    lines = [HealthLine("Company name and address", "Set", WORKING)]
    lines.append(
        HealthLine("Company tax number", "Set", WORKING)
        if said["tax_number"]
        else HealthLine(
            "Company tax number",
            "Missing: invoices with VAT are not issued without it",
            UNKNOWN,
        )
    )
    if vat_unanswered(context.db, context.tenant_id):
        lines.append(HealthLine("VAT", VAT_UNANSWERED, NOT_WORKING))
    elif taxes() is not None and not resolve(
        context.db, CHARGES_VAT, tenant_id=context.tenant_id
    ):
        lines.append(
            HealthLine(
                "VAT",
                'The tax module answers: "The company charges VAT" is off '
                "and has no effect",
                UNKNOWN,
            )
        )
    typed = context.db.scalar(
        select(func.count())
        .select_from(InvoicePayment)
        .where(
            InvoicePayment.tenant_id == context.tenant_id,
            InvoicePayment.account_number.is_not(None),
        )
    )
    if typed and _banking_answers():
        lines.append(
            HealthLine(
                "Typed bank details",
                f"Still printed on invoices ({typed}): choose one of the bank "
                "accounts under Ways to pay",
                UNKNOWN,
            )
        )
    return lines


def _banking_answers() -> bool:
    from dotmac_billing.typed_bank import banking_answers

    return banking_answers()


COMPANY = HealthSection(
    code="billing.invoice_company",
    title=LocalizedText("billing.health.company", "What invoices print"),
    read=_company,
    alarm="workday",
)


__all__ = ["COMPANY", "VAT_ASKED", "missing_details", "vat_unanswered"]
