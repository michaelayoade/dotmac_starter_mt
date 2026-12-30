"""Who didn't answer an earlier mailing, as a choice of recipients.

"Didn't answer" is offered only once replies are taken in, "didn't read" only
once openings are (``contracts.TAKEN_IN``).

Only people a message reached: not those it failed or was held back for. Of
them, only those who say yes to marketing on the new mailing's channel today;
suppression and the daily limits are asked again when it leaves. "Didn't read"
is offered only for a mailing whose channel says whether a message was read;
otherwise that is not known.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final
from uuid import UUID

from dotmac_kernel import channels
from dotmac_kernel.lists import ListContext
from dotmac_party import agreed_addresses
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_campaigns.contracts import (
    CampaignStatus,
    DeliveryState,
    ObservationKind,
    taken_in,
)
from dotmac_campaigns.models import (
    Campaign,
    CampaignRecipient,
    CampaignRecipientStep,
    CampaignRevision,
)

NO_ANSWER: Final = "answer"
NOT_READ: Final = "read"
_REACHED: Final = (DeliveryState.ACCEPTED.value, DeliveryState.DELIVERED.value)
#: As many earlier mailings as a person picks from.
_OFFERED: Final = 100


@dataclass(frozen=True, slots=True)
class Unanswered:
    earlier: UUID
    addresses: list[tuple[UUID, str]]


def _channel_of(db: Session, tenant_id: UUID, campaign_id: UUID) -> str:
    return (
        db.scalar(
            select(CampaignRevision.channel)
            .where(
                CampaignRevision.tenant_id == tenant_id,
                CampaignRevision.campaign_id == campaign_id,
            )
            .order_by(CampaignRevision.revision_number.desc())
            .limit(1)
        )
        or ""
    )


def says_read(code: str) -> bool:
    found = channels.find(code)
    return found is not None and found.reports_read


def options(ctx: ListContext) -> list[tuple[str, str]]:
    rows = ctx.db.execute(
        select(Campaign.id, Campaign.name)
        .where(
            Campaign.tenant_id == ctx.tenant_id,
            Campaign.status.in_(
                (
                    CampaignStatus.SENDING.value,
                    CampaignStatus.PAUSED.value,
                    CampaignStatus.COMPLETED.value,
                )
            ),
        )
        .order_by(Campaign.scheduled_at.desc())
        .limit(_OFFERED)
    ).all()
    found: list[tuple[str, str]] = []
    # with nothing taken in, "didn't ..." would be everybody reached
    answers = taken_in(ObservationKind.REPLY)
    opens = taken_in(ObservationKind.OPEN)
    for campaign_id, name in rows:
        reads = opens and says_read(_channel_of(ctx.db, ctx.tenant_id, campaign_id))
        if answers:
            unknown = "" if reads else " (read: not known)"
            found.append(
                (f"{campaign_id}:{NO_ANSWER}", f"{name}: didn't answer{unknown}")
            )
        if reads:
            found.append((f"{campaign_id}:{NOT_READ}", f"{name}: didn't read"))
    return found


def agreed(db: Session, tenant_id: UUID, channel: str, said: str) -> Unanswered | None:
    """``said`` is one of ``options``' values; None when it is none of them."""
    ref, _, how = said.partition(":")
    try:
        earlier = UUID(ref)
    except ValueError:
        return None
    needs = {NO_ANSWER: ObservationKind.REPLY, NOT_READ: ObservationKind.OPEN}
    if how in needs and not taken_in(needs[how]):
        return None
    if how not in (NO_ANSWER, NOT_READ) or (
        how == NOT_READ and not says_read(_channel_of(db, tenant_id, earlier))
    ):
        return None
    step = CampaignRecipientStep
    rows = db.execute(
        select(
            CampaignRecipient.source_subject_id,
            step.delivery_state,
            step.first_replied_at,
            step.first_opened_at,
            step.first_clicked_at,
        )
        .join(
            step,
            (step.tenant_id == CampaignRecipient.tenant_id)
            & (step.recipient_id == CampaignRecipient.id),
        )
        .where(
            CampaignRecipient.tenant_id == tenant_id,
            CampaignRecipient.campaign_id == earlier,
        )
    ).all()
    reached: set[str] = set()
    out: set[str] = set()
    for subject, state, replied, opened, clicked in rows:
        if state in _REACHED:
            reached.add(subject)
        # an answer to any of its messages; reading also shows in a reply or click
        if replied or (how == NOT_READ and (opened or clicked)):
            out.add(subject)
    quiet = reached - out
    return Unanswered(
        earlier,
        [
            (party, address)
            for party, address in agreed_addresses(db, tenant_id, channel)
            if str(party) in quiet
        ],
    )
