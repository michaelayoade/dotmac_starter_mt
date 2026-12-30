"""A mailing before it is sent: with the setting on (off at the start) it waits for the
organisation's approval process, run by the approvals module. One person is
enough unless the process is changed to ask more. What was approved is kept
there; a change afterwards asks again."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.contributions import (
    ContributionError,
    NothingInstalled,
    partner,
)
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.module_choice import ModuleSwitchedOff
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_template_studio import published_words
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_campaigns.models import CampaignRevision, CampaignStep
from dotmac_campaigns.settings import MAILING_APPROVAL

__all__ = [
    "APPROVAL_POINT",
    "ASKED",
    "ASK_REFUSALS",
    "CANT",
    "NEEDED",
    "NOT_HELD",
    "NOT_HERE",
    "NOT_ON",
    "OTHERS",
    "approval_on",
    "ask",
    "clear",
    "words",
    "words_stand",
]

#: Given by the link ``campaigns_approvals``, composed only when both modules are
#: there: an object with ``ask(ctx, record_id, values)`` and
#: ``clear(db, row, actor)``.
APPROVAL_POINT: Final = "campaigns.approvals"

NOT_ON: Final = T("campaigns.approval.off", "Approval is switched off")
NOT_HERE: Final = T(
    "campaigns.approval.not_here",
    "Approval is needed and the approvals module is not here",
)
CANT: Final = T("campaigns.approval.cant", "Approval is on and can't be asked here")
ASKED: Final = T("campaigns.approval.asked", "Approval is already asked or given")
NEEDED: Final = T(
    "campaigns.approval.needed", "This waits for approval: ask for it first"
)
NOT_HELD: Final = T(
    "campaigns.approval.not_held",
    "No approval stands for this as it is now: ask again",
)
OTHERS: Final = T(
    "campaigns.approval.others",
    "Somebody else asked for approval: they withdraw it first",
)
ASK_REFUSALS: Final = (NOT_ON, NOT_HERE, CANT, ASKED, NEEDED, NOT_HELD, OTHERS)


def approval_on(db: Session, tenant_id: UUID) -> bool:
    return bool(resolve(db, MAILING_APPROVAL, tenant_id=tenant_id))


def _road() -> Any:
    try:
        return partner(APPROVAL_POINT)
    except (ContributionError, NothingInstalled, ModuleSwitchedOff):
        return None


def words(db: Session, tenant_id: UUID, step: Any) -> str:
    """The published version of a step's template, and of the layout around it:
    what a reader would receive today."""
    if not step.template_slug:
        return ""
    return published_words(db, tenant_id, step.template_slug, step.template_channel)


def words_stand(db: Session, row: Any) -> bool:
    """False: approval is on and a template says something else than what was
    approved. Nothing approved yet (approval switched on later) stands."""
    if not approval_on(db, row.tenant_id):
        return True
    latest = db.scalar(
        select(CampaignRevision.id)
        .where(
            CampaignRevision.tenant_id == row.tenant_id,
            CampaignRevision.campaign_id == row.id,
        )
        .order_by(CampaignRevision.revision_number.desc())
        .limit(1)
    )
    steps = db.scalars(
        select(CampaignStep).where(
            CampaignStep.tenant_id == row.tenant_id,
            CampaignStep.revision_id == latest,
        )
    )
    return all(
        one.approved_words is None
        or one.approved_words == words(db, row.tenant_id, one)
        for one in steps
    )


def ask(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """Put it forward as it is now."""
    if not approval_on(ctx.db, ctx.tenant_id):
        raise ActionRefused(NOT_ON)
    if (road := _road()) is None:
        raise ActionRefused(NOT_HERE)
    road.ask(ctx, record_id, values)


def clear(db: Session, row: Any, actor: UUID | None) -> T | None:
    """The words of the refusal, or none: approval is off or was just used.
    With the setting on and no approvals here, nothing goes out."""
    if not approval_on(db, row.tenant_id):
        return None
    if (road := _road()) is None:
        return NOT_HERE
    return road.clear(db, row, actor)
