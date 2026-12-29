"""Whose sending a campaign is, and whether they still may.

Whoever plans, sends or resumes a campaign is kept on it. Their rights, and
their sight of a given audience, are asked again when the messages leave: the
job has no rights of its own.
"""

from __future__ import annotations

from datetime import datetime
from typing import Final
from uuid import UUID

from dotmac_kernel.deps import authorize_party
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.permissions import UndeclaredPermissionError
from dotmac_kernel.person_now import own_sign_in, person_now
from dotmac_kernel.web_surfaces import LocalizedText as T
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_campaigns import service
from dotmac_campaigns.audience import GIVEN, NOT_YOURS, RIGHT_SERVICE, source
from dotmac_campaigns.contracts import CampaignKind
from dotmac_campaigns.models import Campaign, CampaignRecipient

STAFF: Final = "staff"
SENDING_RIGHTS: Final = (
    "campaigns.campaign.plan",
    "campaigns.campaign.send_now",
    "campaigns.campaign.resume",
)
NOT_SERVICE: Final = T("campaigns.not_service", "You may not send service messages")
NO_REPEAT: Final = T(
    "campaigns.repeat.chosen", "Only a campaign to everyone who agreed can repeat"
)


def _chosen(db: Session, tenant_id: UUID, campaign_id: UUID) -> dict[str, set[UUID]]:
    """The people somebody chose, by the list they were chosen from."""
    found: dict[str, set[UUID]] = {}
    for owner, person in db.execute(
        select(
            CampaignRecipient.source_owner, CampaignRecipient.source_subject_id
        ).where(
            CampaignRecipient.tenant_id == tenant_id,
            CampaignRecipient.campaign_id == campaign_id,
            CampaignRecipient.source_owner.startswith(GIVEN),
        )
    ):
        found.setdefault(owner.removeprefix(GIVEN), set()).add(UUID(person))
    return found


def still_theirs(ctx: ListContext, campaign_id: UUID) -> None:
    """A given audience is looked up again with the sender's own rights, and a
    service message needs its right from whoever sends it."""
    campaign = service._campaign(ctx.db, ctx.tenant_id, campaign_id)
    kind = service._revision(ctx.db, ctx.tenant_id, campaign).kind
    if kind == CampaignKind.SERVICE.value and not ctx.can(RIGHT_SERVICE):
        raise ActionRefused(NOT_SERVICE)
    chosen = _chosen(ctx.db, ctx.tenant_id, campaign_id)
    # a repeat takes the people who agreed to marketing that day: never in place
    # of people somebody chose
    if campaign.repeat_every and (chosen or kind == CampaignKind.SERVICE.value):
        raise ActionRefused(NO_REPEAT)
    for code, people in chosen.items():
        found = source(code)
        if found is None or people - set(found.visible(ctx, list(people))):
            raise ActionRefused(NOT_YOURS)


def holds(db: Session, tenant_id: UUID, person: UUID, code: str) -> bool:
    """The kernel's one decision, for a person who is still there."""
    who = person_now(db, tenant_id, person, STAFF)
    tenant = db.get(Tenant, tenant_id)
    if who is None or tenant is None:
        return False
    try:
        return authorize_party(db, tenant=tenant, party=who, code=code)
    except UndeclaredPermissionError:
        return False


def _as(
    db: Session, tenant_id: UUID, person: UUID, campaign_id: UUID, now: datetime
) -> ListContext:
    lists = [source(code) for code in _chosen(db, tenant_id, campaign_id)]
    codes = {RIGHT_SERVICE, *SENDING_RIGHTS}
    codes.update(right for found in lists if found for right in found.rights)
    return ListContext(
        db=db,
        tenant_id=tenant_id,
        actor=(
            person_now(db, tenant_id, person, STAFF)
            if own_sign_in()
            else db.get(Party, person)
        ),
        actor_id=str(person),
        now=now,
        permissions=frozenset(c for c in codes if holds(db, tenant_id, person, c)),
        audience=STAFF,
    )


def may_still_send(
    db: Session, tenant_id: UUID, campaign: Campaign, now: datetime
) -> bool:
    """No sender kept, a sender who left or lost a right: no."""
    person = campaign.sent_by_party_id
    if person is None or person_now(db, tenant_id, person, STAFF) is None:
        return False
    ctx = _as(db, tenant_id, person, campaign.id, now)
    if not any(ctx.can(right) for right in SENDING_RIGHTS):
        return False
    try:
        still_theirs(ctx, campaign.id)
    except ActionRefused:
        return False
    return True
