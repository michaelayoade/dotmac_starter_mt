"""Composed beside the staff letters: the letters a leaver was given from their
notice on, read by the link of their ended employment."""

from __future__ import annotations

import io
import zipfile
from uuid import UUID

from dotmac_kernel.access_links import LinkPurpose
from dotmac_kernel.contributions import Contribution
from dotmac_kernel.display import company_day
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.web_surfaces import LocalizedText
from dotmac_party import confirmed_addresses
from sqlalchemy.orm import Session

from dotmac_people import final_papers, letters
from dotmac_people.own_details import DETAILS_MISSING, DetailsMissing

_TITLE = LocalizedText("people_final_letters.letters", "Your letters")


def _theirs(db: Session, tenant_id: UUID, period_id: UUID) -> list[UUID]:
    found = final_papers.ended(db, tenant_id, period_id)
    if found is None:
        return []
    period, employee = found
    since = final_papers.letters_since(db, tenant_id, employee.id, period.ended_on)
    return [
        document
        for document, _, issued_at in letters.issued(db, tenant_id, employee.id)
        if company_day(db, tenant_id, issued_at) >= since
    ]


def _listed(db: Session, tenant_id: UUID, period_id: UUID) -> list[str]:
    found = final_papers.ended(db, tenant_id, period_id)
    if found is None:
        return []
    theirs = set(_theirs(db, tenant_id, period_id))
    return [
        f"{title} ({company_day(db, tenant_id, issued_at):%Y-%m-%d})"
        for document, title, issued_at in letters.issued(db, tenant_id, found[1].id)
        if document in theirs
    ]


def _ready(db: Session, tenant_id: UUID, period_id: UUID) -> bool:
    return bool(_theirs(db, tenant_id, period_id))


def _read(db: Session, tenant_id: UUID, period_id: UUID) -> tuple[bytes, str] | None:
    documents = _theirs(db, tenant_id, period_id)
    held = io.BytesIO()
    count = 0
    with zipfile.ZipFile(held, "w", zipfile.ZIP_DEFLATED) as out:
        for number, document in enumerate(documents, start=1):
            content = letters.content(db, tenant_id, document)
            if content is not None:
                out.writestr(f"letter-{number}.pdf", content)
                count += 1
    return (held.getvalue(), "application/zip") if count else None


_PURPOSE = LinkPurpose(
    code="people_final_letters.letters",
    title=_TITLE,
    right="people.employee.end",
    kind="employment_period",
    fields=("ended_on",),
    show=final_papers.show,
    address_of=final_papers.address_of(confirmed_addresses),
    documents={"letters": (_TITLE, _read)},
    days=30,
    address_hours=168,
)

_PAGE = LocalizedText("people_final_letters.settings", "Your letters by link")

module = ModuleManifest(
    code="people_final_letters",
    version="0.1.0",
    dependencies=("people", "people_letters", "party"),
    link_purposes=(_PURPOSE,),
    words=(_PAGE,),
    settings_pages=(
        SettingsPageSpec(
            code="people_final_letters.link",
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
            final_papers.FINAL_PAPERS,
            final_papers.FinalPaper(
                "letters", "Letters", _PURPOSE, _ready, confirmed_addresses, _listed
            ),
        ),
        Contribution(
            DETAILS_MISSING,
            DetailsMissing(
                "final_papers",
                final_papers.missing(confirmed_addresses),
                final_papers.goes_to(confirmed_addresses),
                link=final_papers.ADDRESS_PAGE,
            ),
        ),
    ),
)

__all__ = ["module"]
