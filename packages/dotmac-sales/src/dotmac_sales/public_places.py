"""The places a public form offers and what a signed-in customer is told about
coverage. It needs no forms: the staff pages read it too."""

from __future__ import annotations

from collections.abc import Callable
from uuid import UUID

from dotmac_kernel.places import Level, Place
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.web_surfaces import LocalizedText as T
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_sales import coverage
from dotmac_sales.models import Lead
from dotmac_sales.settings import PUBLIC_COVERAGE_SAID

WILL_CHECK = T(
    "sales.public.will_check",
    "We will check whether we serve your address and tell you.",
)
SERVED = T("sales.public.served", "We serve this place.")
NOT_YET = T("sales.public.not_yet", "We do not serve this place yet.")

#: ``(db, tenant_id, lead)``: who asked is written to.
ASKED: list[Callable[[Session, UUID, Lead], None]] = []
#: ``(db, tenant_id)``: can the company write to them now. Empty or no: the
#: button is not offered, so nothing is promised that nobody does.
CAN_TELL: list[Callable[[Session, UUID], bool]] = []


def places(db: Session, tenant_id: UUID) -> tuple[tuple[str, str], ...]:
    """Areas and local governments in use, each with what it lies in."""
    known = {
        row.id: row
        for row in db.execute(
            select(Place.id, Place.name, Place.parent, Place.level, Place.active).where(
                Place.tenant_id == tenant_id
            )
        )
    }

    def said(row) -> str:
        names = []
        while row is not None and row.level != Level.COUNTRY:
            names.append(row.name)
            row = known.get(row.parent)
        return ", ".join(names)

    return tuple(
        sorted(
            (
                (str(row.id), said(row))
                for row in known.values()
                if row.active and row.level in (Level.AREA, Level.LOCAL_GOVERNMENT)
            ),
            key=lambda one: one[1],
        )
    )


def said_of(db: Session, tenant_id: UUID, answer: str | None) -> str:
    """Coverage's answer to somebody signed in: said only where the company
    says it to those who ask."""
    if resolve(db, PUBLIC_COVERAGE_SAID, tenant_id=tenant_id):
        if answer == coverage.YES:
            return SERVED.default
        if answer == coverage.NO:
            return NOT_YET.default
    return WILL_CHECK.default
