"""Composed beside payroll and document rendering: a posted payslip issued as a
PDF, once, and the same bytes given back. The application installs the file store
with ``install_payslip_documents``."""

from __future__ import annotations

import html
from collections.abc import Callable
from typing import Any
from uuid import UUID

from dotmac_document_rendering import (
    ACCESS_POINT,
    IssuedAccess,
    IssuedFiles,
    IssueRequest,
    MadePdf,
    issue_document,
    make_pdf,
    newest_documents,
    reprint_document,
)
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.models import Party
from dotmac_kernel.modules import ModuleManifest
from sqlalchemy import select

from dotmac_payroll import differences, pay
from dotmac_payroll.models import (
    PayrollCalculation,
    PayrollRun,
)
from dotmac_payroll.ports import PAYSLIP_DOCUMENTS, PayslipDocuments
from dotmac_payroll.records import Payslip

RECORD = "payroll.payslip"

_installed: tuple[IssuedFiles, Callable[[str], MadePdf]] | None = None


def install_payslip_documents(
    files: IssuedFiles, *, make: Callable[[str], MadePdf] = make_pdf
) -> None:
    global _installed
    _installed = (files, make)


def _page(db: Any, slip: Payslip, calculation: PayrollCalculation) -> str:
    name = db.scalar(
        select(Party.display_name).where(
            Party.tenant_id == slip.tenant_id, Party.id == UUID(slip.employee_ref)
        )
    )
    lines = differences.page_lines(
        db, slip.tenant_id, slip.id, calculation.id, paper=True
    )
    e = html.escape
    rows = "".join(
        f"<tr><td>{e(name)}</td><td>{amount:,.2f}</td></tr>"
        for _, name, _, amount, _ in lines
    )
    totals = "".join(
        f"<tr><th>{label}</th><th>{value:,.2f}</th></tr>"
        for label, value in (
            ("Gross", calculation.gross_amount),
            ("Deductions", calculation.deduction_amount),
            ("Net", calculation.net_amount),
        )
    )
    return (
        "<!doctype html><meta charset='utf-8'><h1>Payslip</h1>"
        f"<p>{e(name or '')}</p><p>{slip.period_start} to {slip.period_end} "
        f"({e(calculation.currency_code)})</p><table>{rows}{totals}</table>"
    )


def standing_pdf(db: Any, tenant_id: UUID, payslip_id: UUID) -> bytes | None:
    """A posted payslip that stands: as issued, else drawn and not kept."""
    if _installed is None:
        return None
    files, make = _installed
    scope = TenantScope(tenant_id)
    found = db.execute(
        select(Payslip, PayrollCalculation)
        .join(PayrollCalculation, PayrollCalculation.id == Payslip.calculation_id)
        .where(Payslip.tenant_id == tenant_id, Payslip.id == payslip_id)
    ).first()
    if found is None or found[0].released != "yes" or found[0].reversed_at:
        return None
    issued = newest_documents(
        db, scope=scope, record_type=RECORD, record_ids=[payslip_id]
    ).get(payslip_id)
    if issued is not None:
        return reprint_document(db, scope=scope, document_id=issued, files=files)
    return make(_page(db, found[0], found[1])).payload


def payslip_pdf(ctx: Any, payslip_id: UUID) -> tuple[str, bytes]:
    if _installed is None:
        raise pay.Refused("No file store is installed for documents.")
    files, make = _installed
    scope = TenantScope(ctx.tenant_id)
    found = ctx.db.execute(
        select(Payslip, PayrollCalculation, PayrollRun)
        .join(PayrollCalculation, PayrollCalculation.id == Payslip.calculation_id)
        .join(PayrollRun, PayrollRun.id == PayrollCalculation.run_id)
        .where(Payslip.tenant_id == ctx.tenant_id, Payslip.id == payslip_id)
    ).first()
    if found is None or found[2].status != "finalized" or found[0].reversed_at:
        raise pay.Refused("Only a posted payslip that stands is issued.")
    slip, calculation, _ = found
    name = f"payslip-{slip.period_start}-{slip.period_end}.pdf"
    issued = issue_document(
        ctx.db,
        scope=scope,
        request=IssueRequest(
            request_key=f"payslip:{slip.id}",
            record_type=RECORD,
            record_id=slip.id,
            template_code=RECORD,
            template_version="1",
            issued_by=UUID(ctx.actor_id),
            issued_at=ctx.now,
            filename=name,
        ),
        render=lambda _number: make(_page(ctx.db, slip, calculation)),
        files=files,
    )
    return name, reprint_document(
        ctx.db, scope=scope, document_id=issued.id, files=files
    )


def _keep_papers(files: Any) -> None:
    if _installed is None:  # an application's own stays
        install_payslip_documents(files)


module = ModuleManifest(
    code="payroll_documents",
    version="0.1.0",
    dependencies=("payroll", "document_rendering"),
    contributions=(
        Contribution(
            "document_rendering.files_wanted", Partner("payroll", _keep_papers)
        ),
        Contribution(
            ACCESS_POINT, IssuedAccess(RECORD, "Payslip", "payroll.payslip.read")
        ),
        Contribution(PAYSLIP_DOCUMENTS, PayslipDocuments("payroll", payslip_pdf)),
    ),
)

__all__ = ["RECORD", "install_payslip_documents", "module", "payslip_pdf"]
