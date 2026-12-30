"""Sending: durable timers say when, the messages road says how.

Nothing here opens a connection. A due step is rendered from the campaign's
template, checked for consent by the engine and handed to the messages road as
one notice; the integrator's connector for the channel delivers it.
"""

from __future__ import annotations

import sys
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, Final
from uuid import UUID

from dotmac_durable_timers import (
    TimerIdentity as StoredIdentity,
)
from dotmac_durable_timers import (
    TimerOutput as StoredOutput,
)
from dotmac_durable_timers import (
    TimerTrigger,
    accept_trigger,
    cancel_timer,
    current_timer,
    schedule_timer,
)
from dotmac_kernel import channels
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.audit_record import acting
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.consent import suppression_reason
from dotmac_kernel.delivery import DeliveryDeferred
from dotmac_kernel.exceptions import BadRequestError, ConflictError, NotFoundError
from dotmac_kernel.models import Party, PartyRoleGrant
from dotmac_kernel.page_addresses import app_address
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_party import agreed_to_marketing
from dotmac_template_studio import (
    NoticeType,
    message_never_left,
    message_state,
    message_unknown,
    message_unknown_before,
    raise_notice,
    send_raised_again,
)
from dotmac_template_studio import service as templates
from sqlalchemy import case, exists, func, select
from sqlalchemy.orm import Session

from dotmac_campaigns import mailing_link, service
from dotmac_campaigns.approval import approval_on, words, words_stand
from dotmac_campaigns.contracts import (
    CampaignKind,
    CampaignStatus,
    DeliveryState,
    DueWorkTrigger,
    Observation,
    ObservationKind,
    RecipientStepStatus,
    RenderedMessage,
    RenderRequest,
    ScheduledTimer,
    SenderRequest,
    SenderSnapshot,
    TimerAcceptance,
    TimerCancellation,
    TimerIdentity,
    TimerOutput,
    fingerprint,
)
from dotmac_campaigns.models import (
    Campaign,
    CampaignDeliveryIntent,
    CampaignObservation,
    CampaignRecipient,
    CampaignRecipientStep,
    CampaignStep,
)
from dotmac_campaigns.repeating import repeat_due
from dotmac_campaigns.sender import holds, may_still_send
from dotmac_campaigns.settings import FAIL_AFTER, REPLY_TO, REPORT_DAYS, UNKNOWN_DAYS
from dotmac_campaigns.unsubscribe import link

_AGAIN_IN: Final = 900


def _stored(identity: TimerIdentity) -> StoredIdentity:
    return StoredIdentity(
        identity.owner,
        identity.entity_kind,
        identity.entity_id,
        identity.purpose,
    )


class Timers:
    """The engine's timer port over durable timers."""

    def schedule(
        self,
        db: Session,
        *,
        tenant_id: UUID,
        identity: TimerIdentity,
        due_at: datetime,
        output: TimerOutput,
        recorded_at: datetime,
        expires_at: datetime | None,
    ) -> ScheduledTimer:
        made = schedule_timer(
            db,
            scope=TenantScope(tenant_id),
            identity=_stored(identity),
            due_at=due_at,
            output=StoredOutput(output.event_type),
            recorded_at=recorded_at,
            expires_at=expires_at,
        )
        return ScheduledTimer(
            made.timer_id, identity, made.generation, made.due_at, output
        )

    def cancel(
        self,
        db: Session,
        *,
        tenant_id: UUID,
        identity: TimerIdentity,
        recorded_at: datetime,
    ) -> TimerCancellation:
        scope = TenantScope(tenant_id)
        held = current_timer(db, scope=scope, identity=_stored(identity))
        if held is None:
            return TimerCancellation(False, "nothing_scheduled")
        done = cancel_timer(
            db,
            scope=scope,
            identity=_stored(identity),
            observed_generation=held.generation,
            recorded_at=recorded_at,
        )
        return TimerCancellation(done.outcome.value == "canceled", done.outcome.value)

    def accept(
        self,
        db: Session,
        *,
        tenant_id: UUID,
        trigger: DueWorkTrigger,
        accepted_at: datetime | None = None,
    ) -> TimerAcceptance:
        result = accept_trigger(
            db,
            scope=TenantScope(tenant_id),
            trigger=TimerTrigger(
                timer_id=trigger.timer_id,
                identity=_stored(trigger.identity),
                generation=trigger.generation,
                due_at=trigger.due_at,
                output=StoredOutput(trigger.output_event_type),
            ),
            accepted_at=accepted_at or datetime.now(UTC),
        )
        return TimerAcceptance(
            result.outcome.value == "current", result.replayed, result.outcome.value
        )


class Templates:
    """The campaign's published template, filled with the person's values."""

    def __init__(self, db: Session, link: str = "") -> None:
        self.db = db
        self.link = link

    def render(self, request: RenderRequest) -> RenderedMessage:
        subject, body = templates.render_published(
            self.db,
            request.tenant_id,
            request.template_slug,
            request.channel,
            {**request.context, **({"link": self.link} if self.link else {})},
        )
        return RenderedMessage(
            request.template_slug, subject, body, fingerprint([subject, body])
        )


class Senders:
    """Who it comes from is set on the integrator's connection for the channel."""

    def resolve(self, request: SenderRequest) -> SenderSnapshot:
        return SenderSnapshot(
            request.sender_key,
            f"connection:{request.channel}",
            None,
            fingerprint([request.channel, request.sender_key]),
        )


def _still_valid(db: Session, tenant_id: UUID, key: str) -> str | None:
    """Asked just before the message leaves: a campaign that was paused waits,
    a cancelled one sends nothing. Consent was asked when it was handed over and
    is asked again here."""
    campaign_id, recipient_id = (UUID(part) for part in key.split(":")[1:3])
    campaign = db.get(Campaign, campaign_id)
    recipient = db.get(CampaignRecipient, recipient_id)
    if campaign is None or campaign.tenant_id != tenant_id or recipient is None:
        return "campaign_gone"
    if campaign.status == CampaignStatus.CANCELLED:
        return "campaign_cancelled"
    if campaign.status in (CampaignStatus.PAUSED, CampaignStatus.FAILED):
        raise DeliveryDeferred("the campaign is stopped", retry_after=_AGAIN_IN)
    if recipient.address is None or not agreed_to_marketing(
        db, tenant_id, recipient.channel, recipient.address
    ):
        return "no_marketing_consent"
    # "Stop these messages" pressed since it was handed over: it stands in the
    # stop list, not in the yes
    return suppression_reason(
        db,
        tenant_id,
        channel=recipient.channel,
        address=recipient.address,
        category="marketing",
    )


def _service_still_valid(db: Session, tenant_id: UUID, key: str) -> str | None:
    """As `_still_valid`, without the marketing yes: only a stop of everything."""
    campaign_id, recipient_id = (UUID(part) for part in key.split(":")[1:3])
    campaign = db.get(Campaign, campaign_id)
    recipient = db.get(CampaignRecipient, recipient_id)
    if campaign is None or campaign.tenant_id != tenant_id or recipient is None:
        return "campaign_gone"
    if campaign.status == CampaignStatus.CANCELLED:
        return "campaign_cancelled"
    if campaign.status in (CampaignStatus.PAUSED, CampaignStatus.FAILED):
        raise DeliveryDeferred("the campaign is stopped", retry_after=_AGAIN_IN)
    if recipient.address is None:
        return "no_address"
    return suppression_reason(
        db,
        tenant_id,
        channel=recipient.channel,
        address=recipient.address,
        category=service.SERVICE_CATEGORY,
    )


def _message(channel: str, label: str) -> NoticeType:
    return NoticeType(
        code=f"campaigns.{channel}",
        label=label,
        # {link}: the campaign's page, filled by mailing_link
        variables=("subject", "text", "link"),
        audiences=("person",),
        outside=("person",),
        channels=(channel,),
        category="marketing",
        still_valid=_still_valid,
        must_check=True,
        sample={
            "subject": "News",
            "text": "Text",
            "link": "https://www.example.com/page?c=code",
        },
    )


#: The channels whose text is always sent whole, so it carries the stop link.
_WHOLE: Final = ("email", "sms")
NO_STOP: Final = T(
    "campaigns.stop.no_place",
    "A message on this channel would carry no way to stop: its connection has no "
    "template with a place for the text",
)
NOT_ONE_LINE: Final = T(
    "campaigns.stop.one_line",
    "This WhatsApp connection sends the text on one line: write it without line breaks",
)


def _has_break(db: Session, tenant_id: UUID, slug: str, channel: str) -> bool:
    try:
        template = templates.get_by_slug(db, tenant_id, slug, channel)
        published = templates.get_published(db, tenant_id, template.id)
    except NotFoundError:
        return False
    body = "" if published is None else published.body.strip()
    return "\n" in body or "\r" in body


def no_way_to_stop(
    db: Session,
    tenant_id: UUID,
    channel: str,
    connection_id: UUID | None,
    slugs: Sequence[str | None] = (),
) -> T | None:
    """Why a marketing message here would leave without its stop link, or
    nothing. Asked before a mailing is planned, sent or given a later message,
    and again as it is sent."""
    if channel in _WHOLE:
        return None
    place = channels.text_place(db, tenant_id, channel, "marketing", connection_id)
    if not place:
        return NO_STOP
    if place == "line" and any(
        _has_break(db, tenant_id, slug, channel) for slug in slugs if slug
    ):
        return NOT_ONE_LINE
    return None


def _stop_missing(db: Session, tenant_id: UUID, campaign: Campaign) -> str:
    """`no_way_to_stop` for a mailing as it stands, at sending."""
    revision = service._revision(db, tenant_id, campaign)
    if revision.kind == CampaignKind.SERVICE.value:
        return ""
    found = no_way_to_stop(
        db,
        tenant_id,
        revision.channel,
        campaign.connection_id,
        [step.template_slug for step in service._steps(db, tenant_id, revision.id)],
    )
    return "" if found is None else str(found)


MESSAGES: Final = {
    "email": _message("email", "Campaign e-mail"),
    "whatsapp": _message("whatsapp", "Campaign WhatsApp message"),
    "sms": _message("sms", "Campaign SMS"),
}
#: Service messages have their own kinds, so a text written for marketing is
#: never taken for one.
SERVICE_MESSAGES: Final = {
    channel: NoticeType(
        code=f"campaigns.service_{channel}",
        label=label,
        variables=("subject", "text"),
        audiences=("person",),
        outside=("person",),
        channels=(channel,),
        category=service.SERVICE_CATEGORY,
        still_valid=_service_still_valid,
        must_check=True,
        sample={"subject": "Planned work", "text": "Text"},
    )
    for channel, label in (
        ("email", "Service e-mail"),
        ("whatsapp", "Service WhatsApp message"),
        ("sms", "Service SMS"),
    )
}


def messages_of(db: Session, tenant_id: UUID, campaign_id: UUID) -> Any:
    campaign = service._campaign(db, tenant_id, campaign_id)
    kind = service._revision(db, tenant_id, campaign).kind
    return SERVICE_MESSAGES if kind == CampaignKind.SERVICE.value else MESSAGES


CONNECTION_OFF: Final = NoticeType(
    code="campaigns.connection_off",
    label="A mailing waits for its connection",
    variables=("name", "why"),
    audiences=("managers",),
    outside=(),
    channels=("screen", "email"),
    sample={"name": "Made up campaign", "why": "This connection is off"},
)


ADDRESS_MISSING: Final = NoticeType(
    code="campaigns.address_not_set",
    label="A mailing waits for the application's address",
    variables=("name",),
    audiences=("managers",),
    outside=(),
    channels=("screen", "email"),
    sample={"name": "Made up campaign"},
)


def _connection_off(db: Session, tenant_id: UUID, campaign: Campaign) -> str:
    """Why the mailing's own connection can't send now, else "". Nothing takes
    its place."""
    if campaign.connection_id is None:
        return ""
    held = channels.chosen(db, tenant_id, [campaign.connection_id])[0]
    if held.on and held.messages:
        return ""
    return held.why or "This connection is off"


STOPPED: Final = NoticeType(
    code="campaigns.campaign_waits",
    label="A mailing is waiting",
    variables=("name",),
    audiences=("managers",),
    outside=(),
    channels=("screen", "email"),
    sample={"name": "Made up campaign"},
)


def _hold(
    db: Session,
    tenant_id: UUID,
    campaign: Campaign,
    now: datetime,
    why: str = "",
    cause: str = "",
) -> None:
    """Its sender may no longer send it: it waits, and who manages campaigns is
    told. Somebody who may send it resumes it."""
    # imported here: the manifest stands on this file
    from dotmac_campaigns.manifest import module

    cause = cause or ("connection_off" if why else "sender_may_not_send")
    with acting(db, module, Campaign, "pause", cause=cause):
        service.pause_campaign(
            db, tenant_id=tenant_id, campaign_id=campaign.id, paused_at=now
        )
    message = ADDRESS_MISSING if cause == "address_not_set" else None
    tell_waiting(db, tenant_id, campaign, now, why, message)


def tell_waiting(
    db: Session,
    tenant_id: UUID,
    campaign: Campaign,
    now: datetime,
    why: str = "",
    message: NoticeType | None = None,
) -> None:
    """Who manages campaigns is told, once for this campaign and sender."""
    granted = db.scalars(
        select(PartyRoleGrant.party_id)
        .join(Party, Party.id == PartyRoleGrant.party_id)
        .where(Party.tenant_id == tenant_id)
        .distinct()
    ).all()
    managers = [
        p for p in granted if holds(db, tenant_id, p, "campaigns.campaign.change")
    ]
    if managers:
        raise_notice(
            db,
            tenant_id,
            message or (CONNECTION_OFF if why else STOPPED),
            key=(
                f"waits:{campaign.id}:{campaign.sent_by_party_id}:"
                f"{message.code if message else why}"
            )[:200],
            values={"name": campaign.name, **({"why": why} if why else {})},
            audiences={"managers": managers},
            now=now,
        )


def send_due(db: Session, tenant_id: UUID, now: datetime, limit: int = 500) -> int:
    """Hand every due step of a running campaign to the messages road."""
    rows = db.execute(
        select(CampaignRecipientStep, CampaignRecipient)
        .join(
            CampaignRecipient,
            (CampaignRecipient.tenant_id == CampaignRecipientStep.tenant_id)
            & (CampaignRecipient.id == CampaignRecipientStep.recipient_id),
        )
        .join(
            Campaign,
            (Campaign.tenant_id == CampaignRecipientStep.tenant_id)
            & (Campaign.id == CampaignRecipientStep.campaign_id),
        )
        .where(
            CampaignRecipientStep.tenant_id == tenant_id,
            CampaignRecipientStep.status.in_(
                (
                    RecipientStepStatus.SCHEDULED.value,
                    RecipientStepStatus.DEFERRED.value,
                )
            ),
            CampaignRecipientStep.due_at <= now,
            Campaign.status.in_(
                (CampaignStatus.SCHEDULED.value, CampaignStatus.SENDING.value)
            ),
        )
        .order_by(CampaignRecipientStep.due_at)
        .limit(limit)
    ).all()
    sent = 0
    reply_to = str(resolve(db, REPLY_TO, tenant_id=tenant_id) or "").strip()
    allowed: dict[UUID, bool] = {}
    connections: dict[UUID, UUID | None] = {}
    links: dict[UUID, str] = {}
    for row, recipient in rows:
        if row.campaign_id not in allowed:
            campaign = service._campaign(db, tenant_id, row.campaign_id)
            allowed[row.campaign_id] = may_still_send(db, tenant_id, campaign, now)
            if not allowed[row.campaign_id]:
                _hold(db, tenant_id, campaign, now)
            elif why := _connection_off(db, tenant_id, campaign):
                allowed[row.campaign_id] = False
                _hold(db, tenant_id, campaign, now, why)
            elif not words_stand(db, campaign):
                # asked again before it goes on: "Ask approval", then "Resume"
                allowed[row.campaign_id] = False
                _hold(db, tenant_id, campaign, now, cause="words_changed")
            elif why := mailing_link.missing(db, campaign):
                # "{link}" must never leave as written
                allowed[row.campaign_id] = False
                _hold(db, tenant_id, campaign, now, why, cause="link_missing")
            elif why := _stop_missing(db, tenant_id, campaign):
                allowed[row.campaign_id] = False
                _hold(db, tenant_id, campaign, now, why, cause="stop_missing")
            links[row.campaign_id] = mailing_link.link_of(db, campaign)
            connections[row.campaign_id] = campaign.connection_id
        if not allowed[row.campaign_id]:
            continue
        # a marketing message carries its stop link: without the
        # application's address the mailing is paused, so it blocks nobody else
        # and nothing old leaves by itself once the address is set
        if (
            recipient.channel in MESSAGES
            and messages_of(db, tenant_id, row.campaign_id) is MESSAGES
            and not app_address(db, tenant_id)
        ):
            allowed[row.campaign_id] = False
            campaign = service._campaign(db, tenant_id, row.campaign_id)
            _hold(db, tenant_id, campaign, now, cause="address_not_set")
            continue
        identity = service._step_identity(row)
        held = current_timer(
            db, scope=TenantScope(tenant_id), identity=_stored(identity)
        )
        if held is None:
            continue
        result = service.accept_due_work(
            db,
            tenant_id=tenant_id,
            trigger=DueWorkTrigger(
                held.timer_id,
                identity,
                held.generation,
                held.due_at,
                held.output.event_type,
            ),
            timers=Timers(),
            renderer=Templates(db, links.get(row.campaign_id, "")),
            senders=Senders(),
            idempotency_key=f"send:{row.id}:{held.generation}",
            idempotency_expires_at=now + timedelta(days=30),
            accepted_at=now,
        )
        if result.delivery_intent_id is None:
            continue
        intent = db.get(CampaignDeliveryIntent, result.delivery_intent_id)
        if intent is None or intent.channel not in MESSAGES:
            continue
        body = intent.rendered_body
        messages = messages_of(db, tenant_id, row.campaign_id)
        if messages is MESSAGES:
            # WhatsApp: on the same line, a template's place takes no break
            gap = " " if intent.channel == "whatsapp" else "\n\n"
            stop = link(db, tenant_id, recipient.id)
            body = f"{body}{gap}Stop these messages: {stop}"
        said = {"subject": intent.rendered_subject or "", "text": body}
        if messages is MESSAGES:
            said["link"] = links.get(row.campaign_id, "")
        sent += raise_notice(
            db,
            tenant_id,
            messages[intent.channel],
            key=f"campaigns:{row.campaign_id}:{recipient.id}:{row.position}",
            values=said,
            reply_to=reply_to,
            connection_id=connections.get(row.campaign_id),
            audiences={"person": [UUID(recipient.source_subject_id)]},
            now=now,
        )
    return sent


_HEARD: Final = {
    "accepted": DeliveryState.ACCEPTED,
    "delivered": DeliveryState.DELIVERED,
    "rejected": DeliveryState.REJECTED,
    "bounced": DeliveryState.BOUNCED,
    "failed": DeliveryState.FAILED,
    "suppressed": DeliveryState.SUPPRESSED,
    "unknown": DeliveryState.UNKNOWN,
}


def record_outcomes(
    db: Session, tenant_id: UUID, now: datetime, limit: int = 500
) -> int:
    """Ask the messages road what became of what was handed over. Without this a
    step never finishes: no later step is sent and no campaign completes."""
    rows = db.execute(
        select(CampaignRecipientStep, CampaignDeliveryIntent)
        .join(
            CampaignDeliveryIntent,
            (CampaignDeliveryIntent.tenant_id == CampaignRecipientStep.tenant_id)
            & (CampaignDeliveryIntent.recipient_step_id == CampaignRecipientStep.id),
        )
        .where(
            CampaignRecipientStep.tenant_id == tenant_id,
            CampaignRecipientStep.status == RecipientStepStatus.INTENT_PUBLISHED.value,
        )
        .order_by(CampaignRecipientStep.updated_at)
        .limit(limit)
    ).all()
    heard = 0
    for step, intent in rows:
        if intent.channel not in MESSAGES:
            continue
        key = f"campaigns:{step.campaign_id}:{step.recipient_id}:{step.position}"
        code = messages_of(db, tenant_id, step.campaign_id)[intent.channel].code
        state = message_state(db, tenant_id, code, key)
        if state == "failed" and message_unknown(db, tenant_id, code, key):
            state = "unknown"
        if state not in _HEARD or (
            state == "unknown" and step.delivery_state == DeliveryState.UNKNOWN.value
        ):
            # Look at the others first next time.
            step.updated_at = now
            continue
        _record(db, tenant_id, step, intent, state, now)
        heard += 1
    return heard + _later_reports(db, tenant_id, now, limit)


def _record(
    db: Session,
    tenant_id: UUID,
    step: CampaignRecipientStep,
    intent: CampaignDeliveryIntent,
    state: str,
    now: datetime,
    *,
    later: bool = False,
) -> None:
    said = {"dispatch": str(intent.dispatch_id), "state": state}
    # after "try again" the same message may end the same way a second time
    campaign = db.get(Campaign, step.campaign_id)
    again = campaign.retried_at if campaign is not None else None
    event = f"{intent.dispatch_id}:{state}"
    if again is not None:
        event = f"{event}:{int(again.timestamp())}"
    service.record_observation(
        db,
        tenant_id=tenant_id,
        observation=Observation(
            dispatch_id=intent.dispatch_id,
            kind=ObservationKind.DELIVERY,
            source_owner="template_studio",
            source_event_id=event,
            source_fingerprint=fingerprint(said),
            occurred_at=now,
            delivery_state=_HEARD[state],
        ),
        timers=Timers(),
        idempotency_expires_at=now + timedelta(days=30),
        recorded_at=now,
        accepted_finishes=True,
        later=later,
    )


def _later_reports(db: Session, tenant_id: UUID, now: datetime, limit: int) -> int:
    """A step is done once its message was taken. That it arrived, or came back,
    can be said days later: it is recorded beside the step, which stays done."""
    days = int(resolve(db, REPORT_DAYS, tenant_id=tenant_id))
    if days <= 0:
        return 0
    rows = db.execute(
        select(CampaignRecipientStep, CampaignDeliveryIntent)
        .join(
            CampaignDeliveryIntent,
            (CampaignDeliveryIntent.tenant_id == CampaignRecipientStep.tenant_id)
            & (CampaignDeliveryIntent.recipient_step_id == CampaignRecipientStep.id),
        )
        .where(
            CampaignRecipientStep.tenant_id == tenant_id,
            CampaignRecipientStep.status == RecipientStepStatus.RESOLVED.value,
            CampaignRecipientStep.delivery_state.in_(
                (DeliveryState.ACCEPTED.value, DeliveryState.DELIVERED.value)
            ),
            CampaignRecipientStep.resolved_at >= now - timedelta(days=days),
        )
        .order_by(CampaignRecipientStep.updated_at)
        .limit(limit)
    ).all()
    heard = 0
    for step, intent in rows:
        if intent.channel not in MESSAGES:
            continue
        key = f"campaigns:{step.campaign_id}:{step.recipient_id}:{step.position}"
        code = messages_of(db, tenant_id, step.campaign_id)[intent.channel].code
        state = message_state(db, tenant_id, code, key)
        first = step.delivery_state == DeliveryState.ACCEPTED.value
        news = state == "bounced" or (state == "delivered" and first)
        if not news:
            step.updated_at = now  # the others first next time
            continue
        _record(db, tenant_id, step, intent, state, now, later=True)
        heard += 1
    return heard


def _as_approved(
    db: Session,
    tenant_id: UUID,
    step: CampaignRecipientStep,
    intent: CampaignDeliveryIntent,
) -> bool:
    """With approval on, a message made before goes again only when it is, word
    for word, what the approved template makes today."""
    if not approval_on(db, tenant_id):
        return True
    sequence = db.get(CampaignStep, step.step_id)
    if sequence is None or sequence.approved_words is None:
        return True
    if words(db, tenant_id, sequence) != sequence.approved_words:
        return False
    recipient = db.get(CampaignRecipient, step.recipient_id)
    if recipient is None:
        return False
    try:
        campaign = service._campaign(db, tenant_id, step.campaign_id)
        made = Templates(db, mailing_link.link_of(db, campaign)).render(
            RenderRequest(
                tenant_id=tenant_id,
                template_slug=sequence.template_slug,
                channel=sequence.template_channel,
                context=dict(recipient.context),
            )
        )
    except (BadRequestError, ConflictError, NotFoundError, ValueError):
        return False
    return made.fingerprint_sha256 == intent.rendered_fingerprint


def _given_up(db: Session, tenant_id: UUID, campaign_id: UUID) -> tuple[list[Any], int]:
    """Steps whose message ended without leaving or being refused, with the
    notice and occurrence it was raised as; and how many of them are left out
    because they were made with other words than the approved ones."""
    messages = messages_of(db, tenant_id, campaign_id)
    rows = db.execute(
        select(CampaignRecipientStep, CampaignDeliveryIntent)
        .join(
            CampaignDeliveryIntent,
            (CampaignDeliveryIntent.tenant_id == CampaignRecipientStep.tenant_id)
            & (CampaignDeliveryIntent.recipient_step_id == CampaignRecipientStep.id),
        )
        .where(
            CampaignRecipientStep.tenant_id == tenant_id,
            CampaignRecipientStep.campaign_id == campaign_id,
            CampaignRecipientStep.status == RecipientStepStatus.RESOLVED.value,
            CampaignRecipientStep.delivery_state == DeliveryState.FAILED.value,
        )
    ).all()
    found: list[Any] = []
    other = 0
    for step, intent in rows:
        if intent.channel not in messages:
            continue
        code = messages[intent.channel].code
        key = f"campaigns:{step.campaign_id}:{step.recipient_id}:{step.position}"
        if _as_approved(db, tenant_id, step, intent):
            found.append((step, code, key))
        elif message_never_left(db, tenant_id, code, key):
            other += 1
    return found, other


def count_unsent(db: Session, tenant_id: UUID, campaign_id: UUID) -> tuple[int, int]:
    """How many `send_unsent_again` would send now, and how many it leaves out
    for their words. Reads only."""
    found, other = _given_up(db, tenant_id, campaign_id)
    sendable = sum(
        message_never_left(db, tenant_id, code, key) for _, code, key in found
    )
    return sendable, other


def leave_old_unknown(db: Session, tenant_id: UUID, now: datetime) -> int:
    """A running mailing doesn't wait for ever on messages that may have
    arrived: after the set days they are left as unknown. The days count from
    the later of handing over and sending again, and one sent again that still
    waits is not touched. Nothing is sent."""
    days = int(resolve(db, UNKNOWN_DAYS, tenant_id=tenant_id))
    if days <= 0:
        return 0
    before = now - timedelta(days=days)
    rows = db.execute(
        select(CampaignRecipientStep, CampaignDeliveryIntent)
        .join(
            CampaignDeliveryIntent,
            (CampaignDeliveryIntent.tenant_id == CampaignRecipientStep.tenant_id)
            & (CampaignDeliveryIntent.recipient_step_id == CampaignRecipientStep.id),
        )
        .join(Campaign, Campaign.id == CampaignRecipientStep.campaign_id)
        .where(
            CampaignRecipientStep.tenant_id == tenant_id,
            Campaign.status == CampaignStatus.SENDING.value,
            CampaignRecipientStep.status == RecipientStepStatus.INTENT_PUBLISHED.value,
            CampaignRecipientStep.delivery_state == DeliveryState.UNKNOWN.value,
            CampaignDeliveryIntent.published_at <= before,
        )
    ).all()
    old: dict[UUID, list[UUID]] = {}
    for step, intent in rows:
        if intent.channel not in MESSAGES:
            continue
        code = messages_of(db, tenant_id, step.campaign_id)[intent.channel].code
        key = f"campaigns:{step.campaign_id}:{step.recipient_id}:{step.position}"
        if message_unknown_before(db, tenant_id, code, key, before):
            old.setdefault(step.campaign_id, []).append(step.id)
    total = 0
    for campaign_id, steps in old.items():
        left = service.leave_unknown(
            db,
            tenant_id=tenant_id,
            campaign_id=campaign_id,
            timers=Timers(),
            at=now,
            only=steps,
        )
        if left:
            write_audit_event(
                db,
                tenant_id=tenant_id,
                actor_type="system",
                actor_id="campaigns.send_due",
                action="campaigns.campaign.leave_unknown",
                entity_type="campaign",
                entity_id=str(campaign_id),
                details={"left": left},
            )
        total += left
    return total


def finish_idle(db: Session, tenant_id: UUID, now: datetime) -> None:
    """A mailing that is sending, has its people and nothing open is finished:
    after "Resume" nothing else would ever say so. Never one on people's dates,
    which has no people of its own."""
    idle = db.scalars(
        select(Campaign.id).where(
            Campaign.tenant_id == tenant_id,
            Campaign.status == CampaignStatus.SENDING.value,
            func.coalesce(Campaign.repeat_every, "") != "date",
            exists().where(
                CampaignRecipient.tenant_id == tenant_id,
                CampaignRecipient.campaign_id == Campaign.id,
            ),
            ~exists().where(
                CampaignRecipientStep.tenant_id == tenant_id,
                CampaignRecipientStep.campaign_id == Campaign.id,
                CampaignRecipientStep.resolved_at.is_(None),
            ),
        )
    ).all()
    for campaign_id in idle:
        service.reconcile_campaign(
            db, tenant_id=tenant_id, campaign_id=campaign_id, reconciled_at=now
        )


def send_unsent_again(
    db: Session, tenant_id: UUID, campaign_id: UUID, actor_party_id: UUID, now: datetime
) -> int:
    """For "Send again to those not reached": messages the relay gave up before
    any provider could have taken them are sent once more. A provider's refusal
    stays refused, and what may have arrived stays "unknown" for a person."""
    sent = 0
    for step, code, key in _given_up(db, tenant_id, campaign_id)[0]:
        if send_raised_again(db, tenant_id, code, key, actor_party_id=actor_party_id):
            step.status = RecipientStepStatus.INTENT_PUBLISHED.value
            step.delivery_state = DeliveryState.INTENT_PUBLISHED.value
            step.resolved_at = None
            step.updated_at = now
            sent += 1
    db.flush()
    return sent


def fail_refused(db: Session, tenant_id: UUID, now: datetime) -> int:
    """A running campaign whose every message was refused stops as failed, so
    that it can be tried again once the cause is put right. One accepted
    message and it goes on. Fewer recipients than the setting: it completes,
    with the refusals in its results."""
    threshold = int(resolve(db, FAIL_AFTER, tenant_id=tenant_id))
    good = (DeliveryState.ACCEPTED.value, DeliveryState.DELIVERED.value)
    bad = (DeliveryState.REJECTED.value, DeliveryState.FAILED.value)
    since = func.coalesce(Campaign.retried_at, Campaign.created_at)
    rows = db.execute(
        select(
            Campaign.id,
            func.sum(case((CampaignObservation.delivery_state.in_(bad), 1), else_=0)),
            func.sum(case((CampaignObservation.delivery_state.in_(good), 1), else_=0)),
        )
        .join(
            CampaignObservation,
            (CampaignObservation.tenant_id == Campaign.tenant_id)
            & (CampaignObservation.campaign_id == Campaign.id),
        )
        .where(
            Campaign.tenant_id == tenant_id,
            Campaign.status.in_(
                (CampaignStatus.SCHEDULED.value, CampaignStatus.SENDING.value)
            ),
            # after "try again", what failed before does not count
            CampaignObservation.occurred_at >= since,
        )
        .group_by(Campaign.id)
    ).all()
    failed = 0
    for campaign_id, refused, accepted in rows:
        if accepted or refused < threshold:
            continue
        # imported here: the manifest stands on this file
        from dotmac_campaigns.manifest import module

        with acting(db, module, Campaign, "failed", cause="sending_failed"):
            service.fail_campaign(
                db,
                tenant_id=tenant_id,
                campaign_id=campaign_id,
                reason=f"All {refused} messages were refused",
                failed_at=now,
            )
        failed += 1
    return failed


def purge_job(db: Session, scope: Any, run_context: Any) -> Any:
    """Empty the addresses and texts whose days are over (the company's
    "Days the addresses are kept", taken when the campaign was planned)."""
    now = datetime.now(UTC)
    purged = 0
    while found := service.purge_expired_pii(
        db, tenant_id=scope.tenant_id, before=now, limit=1000, scrubbed_at=now
    ):
        purged += found
    runner = sys.modules[type(run_context).__module__]
    return runner.JobOutcome(detail="purged", counters={"rows": purged})


def send_job(db: Session, scope: Any, run_context: Any) -> Any:
    now = datetime.now(UTC)
    heard = record_outcomes(db, scope.tenant_id, now)
    failed = fail_refused(db, scope.tenant_id, now)
    repeated = repeat_due(db, scope.tenant_id, now)
    sent = send_due(db, scope.tenant_id, now)
    left = leave_old_unknown(db, scope.tenant_id, now)
    finish_idle(db, scope.tenant_id, now)
    # The outcome class belongs to the runner, which a module never imports.
    runner = sys.modules[type(run_context).__module__]
    return runner.JobOutcome(
        detail="sent",
        counters={
            "messages": sent,
            "repeats": repeated,
            "outcomes": heard,
            "failed": failed,
            "unknown_left": left,
        },
    )
