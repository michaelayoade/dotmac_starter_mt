"""Composed beside payroll: the last payslip, read by the link of an ended
employment. Sent under payroll's own right."""

from __future__ import annotations

from uuid import UUID

from dotmac_kernel.access_links import LinkPurpose
from dotmac_kernel.contributions import Contribution
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.web_surfaces import LocalizedText
from dotmac_party import confirmed_addresses
from dotmac_people import (
    FINAL_PAPERS,
    FinalPaper,
    final_papers_address_of,
    final_papers_ended,
    final_papers_show,
)
from sqlalchemy.orm import Session

from dotmac_payroll import documents, last_standing_payslip
from dotmac_payroll.web import READ

_TITLE = LocalizedText("payroll_final_papers.payslip", "Your last payslip")


def _last(db: Session, tenant_id: UUID, period_id: UUID) -> UUID | None:
    """The payslip over the last day that counts now: a reversed one never."""
    found = final_papers_ended(db, tenant_id, period_id)
    if found is None:
        return None
    period, employee = found
    return last_standing_payslip(db, tenant_id, str(employee.party_id), period.ended_on)


def _ready(db: Session, tenant_id: UUID, period_id: UUID) -> bool:
    return _last(db, tenant_id, period_id) is not None


def _read(db: Session, tenant_id: UUID, period_id: UUID) -> tuple[bytes, str] | None:
    slip = _last(db, tenant_id, period_id)
    content = None if slip is None else documents.standing_pdf(db, tenant_id, slip)
    return None if content is None else (content, "application/pdf")


_PURPOSE = LinkPurpose(
    code="payroll_final_papers.payslip",
    title=_TITLE,
    right=READ,
    kind="employment_period",
    fields=("ended_on",),
    show=final_papers_show,
    address_of=final_papers_address_of(confirmed_addresses),
    documents={"payslip": (_TITLE, _read)},
    days=30,
    address_hours=168,
)

_PAGE = LocalizedText("payroll_final_papers.settings", "Last payslip by link")

module = ModuleManifest(
    code="payroll_final_papers",
    version="0.1.0",
    dependencies=("people", "payroll", "payroll_documents", "party"),
    link_purposes=(_PURPOSE,),
    words=(_PAGE,),
    settings_pages=(
        SettingsPageSpec(
            code="payroll_final_papers.link",
            title=_PAGE,
            group="people",
            fields=tuple(
                SettingsField("auth", spec.key, "number", section="link")
                for spec in _PURPOSE.settings()
            ),
            sections=(SettingsSection("link", _PAGE),),
            read="people.final_papers.change",
            manage="people.final_papers.change",
        ),
    ),
    contributions=(
        Contribution(
            FINAL_PAPERS,
            FinalPaper("payslip", "Payslip", _PURPOSE, _ready, confirmed_addresses),
        ),
    ),
)

__all__ = ["module"]
