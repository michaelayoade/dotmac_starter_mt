"""Flush-only: a new duty, and what a reporting command refuses with."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy.orm import Session

from dotmac_compliance_reporting.models import ReportingObligation


class ComplianceRefused(ValueError):
    """A reporting transition cannot preserve its evidence contract."""


def create_obligation(
    db: Session, *, tenant_id: UUID, code: str, jurisdiction: str, title: str
) -> ReportingObligation:
    if not code.strip() or not jurisdiction.strip() or not title.strip():
        raise ComplianceRefused("code, jurisdiction and title are required")
    row = ReportingObligation(
        tenant_id=tenant_id,
        code=code,
        jurisdiction=jurisdiction,
        title=title,
        active=True,
    )
    db.add(row)
    db.flush()
    return row


__all__ = ["ComplianceRefused", "create_obligation"]
