"""A reply counts for the mailing it answers: a lead made from a conversation,
whose writer got a WhatsApp mailing lately, is counted for that mailing's
campaign. Answers ``sales.reply_campaign``; a campaign somebody says, a code or
an advert goes before it (Sales decides that)."""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta
from typing import Final
from uuid import UUID

from dotmac_kernel.settings_resolver import resolve
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_campaigns import service
from dotmac_campaigns.contracts import DeliveryState, UnsubscribeRequest
from dotmac_campaigns.models import (
    Campaign,
    CampaignDeliveryIntent,
    CampaignRecipient,
    CampaignRecipientStep,
)
from dotmac_campaigns.settings import REPLY_DAYS

__all__ = ["campaign_of_reply", "stop_by_word"]

#: What never reached anybody can't be answered.
_NOT_REACHED: Final = (
    DeliveryState.FAILED.value,
    DeliveryState.REJECTED.value,
    DeliveryState.BOUNCED.value,
    DeliveryState.SUPPRESSED.value,
    DeliveryState.CANCELLED.value,
)

#: How long the same message handed in again is known.
_REPEATS_DAYS: Final = 30


def campaign_of_reply(
    db: Session, tenant_id: UUID, channel: str, contact: str, at: datetime
) -> UUID | None:
    """The campaign of the last mailing ``contact`` got before ``at``, within
    the set days. None where that mailing is part of no campaign, and on any
    channel but WhatsApp: no other brings replies in."""
    if channel != "whatsapp":
        return None
    days = int(resolve(db, REPLY_DAYS, tenant_id=tenant_id))
    if days <= 0:
        return None
    step, intent = CampaignRecipientStep, CampaignDeliveryIntent
    return db.scalar(
        select(Campaign.marketing_campaign_id)
        .join(
            CampaignRecipient,
            (CampaignRecipient.tenant_id == Campaign.tenant_id)
            & (CampaignRecipient.campaign_id == Campaign.id),
        )
        .join(
            step,
            (step.tenant_id == CampaignRecipient.tenant_id)
            & (step.recipient_id == CampaignRecipient.id),
        )
        .join(
            intent,
            (intent.tenant_id == step.tenant_id)
            & (intent.recipient_step_id == step.id),
        )
        .where(
            Campaign.tenant_id == tenant_id,
            CampaignRecipient.channel == channel,
            CampaignRecipient.address_hash == service._address_hash(channel, contact),
            step.delivery_state.notin_(_NOT_REACHED),
            intent.published_at <= at,
            intent.published_at >= at - timedelta(days=days),
        )
        .order_by(intent.published_at.desc())
        .limit(1)
    )


def stop_by_word(
    db: Session,
    tenant_id: UUID,
    channel: str,
    address: str,
    event_ref: str,
    at: datetime,
) -> None:
    """``inbox.stop_word``: somebody wrote "STOP" and nothing else. It does what
    the stop link does, for marketing to this address on this channel, whether a
    mailing was sent to them or not."""
    service.request_unsubscribe(
        db,
        tenant_id=tenant_id,
        command=UnsubscribeRequest(
            channel=channel,
            address=address,
            source_owner="inbox.stop_word",
            source_event_id=event_ref,
            source_fingerprint=hashlib.sha256(event_ref.encode()).hexdigest(),
            requested_at=at,
        ),
        idempotency_expires_at=at + timedelta(days=_REPEATS_DAYS),
    )
