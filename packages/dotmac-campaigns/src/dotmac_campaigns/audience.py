"""Who a campaign goes to: everyone who said yes to marketing on its channel
(``take_agreed``; anyone who said no anywhere is left out, and is asked about
again before each message leaves), or an audience somebody hands over, for
example a selection from the customers' list.

The module that keeps those records contributes an ``AudienceSource`` to
``campaigns.audience_sources``; campaigns never reads its tables. The caller
says:

    give(ctx, campaign_id, "customer", ids)

``ctx`` is the sender's own: ``people`` answers only for records that person may
see, and ``visible`` is asked again when the campaign is planned or sent. If
anybody is no longer theirs to see, nothing is sent and they choose again.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Final
from uuid import UUID

from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_party import agreed_addresses, contact_addresses
from sqlalchemy.orm import Session

from dotmac_campaigns import service
from dotmac_campaigns.contracts import (
    AudienceBatch,
    AudienceCandidate,
    CampaignKind,
    fingerprint,
)

AUDIENCE_POINT: Final = "campaigns.audience_sources"
RIGHT_SERVICE: Final = "campaigns.campaign.service"
GIVEN: Final = "given:"

NOBODY_GIVEN: Final = T("campaigns.given.nobody", "Nobody there can be written to")
NOT_YOURS: Final = T("campaigns.given.not_yours", "Choose the people again")


@dataclass(frozen=True, slots=True)
class AudienceSource:
    code: str
    #: ``(ctx, record ids) -> party ids`` of those the person may see.
    people: Callable[[ListContext, Sequence[UUID]], Sequence[UUID]]
    #: ``(ctx, party ids) -> those still theirs to see``.
    visible: Callable[[ListContext, Sequence[UUID]], Sequence[UUID]]
    #: The rights ``visible`` asks ``ctx`` for. At sending there is no sign-in:
    #: the context holds these, where the sender still has them.
    rights: tuple[str, ...] = ()


def source(code: str) -> AudienceSource | None:
    try:
        entries = active_contributions(AUDIENCE_POINT)
    except ContributionError:
        return None
    for entry in entries:
        if isinstance(entry, AudienceSource) and entry.code == code:
            return entry
    return None


def give(
    ctx: ListContext, campaign_id: UUID, code: str, record_ids: Sequence[UUID]
) -> int:
    """Make these the campaign's people. Returns how many have an address."""
    if not ctx.can("campaigns.campaign.choose"):
        raise ActionRefused(NOT_YOURS)
    found = source(code)
    if found is None:
        raise ActionRefused(NOT_YOURS)
    campaign = service._campaign(ctx.db, ctx.tenant_id, campaign_id, lock=True)
    revision = service._revision(ctx.db, ctx.tenant_id, campaign)
    if revision.kind == CampaignKind.SERVICE.value and not ctx.can(RIGHT_SERVICE):
        raise ActionRefused(NOT_YOURS)
    if campaign.repeat_every == "date":
        raise ActionRefused(NOT_YOURS)
    people = list(dict.fromkeys(found.people(ctx, list(record_ids))))
    addresses = contact_addresses(
        ctx.db,
        ctx.tenant_id,
        people,
        revision.channel,
        # a yes to offers opens offers only: no service message goes there
        offers=revision.kind != CampaignKind.SERVICE.value,
    )
    if not addresses:
        raise ActionRefused(NOBODY_GIVEN)
    now = datetime.now(UTC)
    version = now.isoformat()
    service.ingest_audience(
        ctx.db,
        tenant_id=ctx.tenant_id,
        campaign_id=campaign_id,
        batch=AudienceBatch(
            f"{GIVEN}{code}",
            version,
            fingerprint([str(person) for person, _ in addresses]),
            "chosen from a list",
            tuple(
                AudienceCandidate(
                    str(person), revision.channel, address, {}, "chosen from a list"
                )
                for person, address in addresses
            ),
        ),
        idempotency_key=f"given:{campaign_id}:{version}",
        idempotency_expires_at=now + timedelta(days=1),
        evaluated_at=now,
    )
    return len(addresses)


_WHY = "agreed to marketing"


def take_agreed(
    db: Session,
    tenant_id: UUID,
    campaign_id: UUID,
    channel: str,
    people: list[tuple[UUID, str]] | None,
    now: datetime,
) -> bool:
    """False when nobody agreed: nothing is added."""
    if people is None:
        people = agreed_addresses(db, tenant_id, channel)
    if not people:
        return False
    version = now.isoformat()
    service.ingest_audience(
        db,
        tenant_id=tenant_id,
        campaign_id=campaign_id,
        batch=AudienceBatch(
            "party",
            version,
            fingerprint([str(person) for person, _ in people]),
            _WHY,
            tuple(
                AudienceCandidate(str(person), channel, address, {}, _WHY)
                for person, address in people
            ),
        ),
        idempotency_key=f"audience:{campaign_id}:{version}",
        idempotency_expires_at=now + timedelta(days=1),
        evaluated_at=now,
    )
    return True
