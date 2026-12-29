"""People with sales: a leaver's open leads stand on "To hand over". Nothing is
reassigned by itself. Runs exactly when both run."""

from __future__ import annotations

from uuid import UUID

from dotmac_kernel.contributions import Contribution
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.web_surfaces import LocalizedText
from dotmac_people import HANDOVER, HandoverSource
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_sales.definitions import give_to
from dotmac_sales.models import Lead

_GONE = LocalizedText("people.handover.gone", "This is not theirs any more")
_DONE = ("won", "lost")


def _items(db: Session, tenant_id: UUID, person: UUID) -> list[tuple[str, str]]:
    rows = db.scalars(
        select(Lead)
        .where(
            Lead.tenant_id == tenant_id,
            Lead.owner_id == person,
            Lead.status.not_in(_DONE),
        )
        .order_by(Lead.title)
    )
    return [(str(row.id), f"{row.subject_label}: {row.title}") for row in rows]


def _give(ctx: ListContext, key: str, holder: UUID, to: UUID) -> None:
    lead = ctx.db.get(Lead, UUID(key), with_for_update=True)
    if lead is None or lead.tenant_id != ctx.tenant_id or lead.owner_id != holder:
        raise ActionRefused(_GONE)
    give_to(ctx, lead.id, to)


module = ModuleManifest(
    code="people_sales",
    version="0.1.0a1",
    core=False,
    joins=("people", "sales"),
    job_package="dotmac_sales",
    effects=("none",),
    contributions=(
        Contribution(
            HANDOVER,
            HandoverSource("lead", "Lead", "sales.lead.give", _items, _give),
        ),
    ),
)

__all__ = ["module"]
