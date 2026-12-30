"""Composed beside the inbox's queues: a team that a queue names is not switched
off under it."""

from __future__ import annotations

from uuid import UUID

from dotmac_kernel.contributions import Contribution
from dotmac_kernel.modules import ModuleManifest
from dotmac_workforce.ports import TEAM_NAMED_POINT, TeamNamed
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_inbox_operations.contracts import MemberKind
from dotmac_inbox_operations.models import InboxQueue, InboxQueueMember


def queues_naming(db: Session, tenant_id: UUID, team_id: UUID) -> list[str]:
    names = db.scalars(
        select(InboxQueue.name)
        .join(
            InboxQueueMember,
            (InboxQueueMember.tenant_id == InboxQueue.tenant_id)
            & (InboxQueueMember.queue_id == InboxQueue.id),
        )
        .where(
            InboxQueue.tenant_id == tenant_id,
            InboxQueueMember.member_kind == MemberKind.TEAM,
            InboxQueueMember.member_id == team_id,
        )
        .order_by(InboxQueue.name)
    )
    return [f"the inbox queue {name}" for name in names]


module = ModuleManifest(
    code="workforce_inbox",
    version="0.1.0",
    joins=("workforce", "inbox_operations"),
    effects=("none",),
    contributions=(Contribution(TEAM_NAMED_POINT, TeamNamed("inbox", queues_naming)),),
)

__all__ = ["module", "queues_naming"]
