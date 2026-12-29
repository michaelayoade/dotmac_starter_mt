"""Said on a claim or advance not yet decided while the secondary approver, or
approval altogether, is switched off: who decides now, who switched it off and
when."""

from __future__ import annotations

from collections.abc import Sequence
from uuid import UUID

from dotmac_approvals import ProcessDeclaration, approval_switched_off
from dotmac_kernel.models import Party
from dotmac_kernel.records import Entry
from dotmac_kernel.settings_models import DomainSettingHistory
from dotmac_kernel.settings_resolver import resolve
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_expenses.money_settings import SECONDARY_APPROVER


def _name(db: Session, tenant_id: UUID, person: UUID | None) -> str:
    if person is None:
        return ""
    return (
        db.scalar(
            select(Party.display_name).where(
                Party.tenant_id == tenant_id, Party.id == person
            )
        )
        or ""
    )


def said(
    db: Session,
    tenant_id: UUID,
    declaration: ProcessDeclaration,
    approvers: Sequence[str],
) -> list[Entry]:
    """``approvers`` are those the open step asks; none before it is sent."""
    out = []
    off = approval_switched_off(db, tenant_id=tenant_id, declaration=declaration)
    if off is not None:
        out.append(
            Entry(
                f"approval-off:{off.id}",
                off.at,
                _name(db, tenant_id, off.by),
                "Approval is switched off: nobody decides",
                "Switched off",
                "warning",
            )
        )
    elif not resolve(db, SECONDARY_APPROVER, tenant_id=tenant_id):
        change = db.scalars(
            select(DomainSettingHistory)
            .where(
                DomainSettingHistory.tenant_id == tenant_id,
                DomainSettingHistory.domain == SECONDARY_APPROVER.domain,
                DomainSettingHistory.key == SECONDARY_APPROVER.key,
            )
            .order_by(DomainSettingHistory.changed_at.desc())
            .limit(1)
        ).first()
        if change is None:
            return out
        who = ", ".join(approvers)
        text = "The secondary approver is switched off: one approver decides now"
        out.append(
            Entry(
                f"second-off:{change.id}",
                change.changed_at,
                _name(db, tenant_id, change.changed_by_party_id),
                f"{text}, {who}" if who else text,
                "Switched off",
                "warning",
            )
        )
    return out


__all__ = ["said"]
