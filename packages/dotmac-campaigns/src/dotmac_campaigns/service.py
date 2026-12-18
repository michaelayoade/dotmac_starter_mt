"""One provider-neutral campaign lifecycle in the caller's transaction.

Every query carries tenant scope even though Postgres RLS enforces it again.
Services mutate and flush; no function creates a session, commits or rolls back.
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Collection, Mapping
from datetime import UTC, datetime, time, timedelta
from typing import Final
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dotmac_kernel.consent import (
    is_marketing,
    normalize_address,
    suppress,
    suppression_reason,
)
from dotmac_kernel.idempotency import execute_once, fingerprint_of
from dotmac_kernel.messaging.models import OutboxEvent
from dotmac_kernel.messaging.outbox import enqueue_event
from sqlalchemy import ColumnElement, and_, case, exists, func, or_, select, union
from sqlalchemy.orm import Session, aliased

from dotmac_campaigns.contracts import (
    AudienceBatch,
    AudienceIngestionResult,
    AuthorizedDelivery,
    CampaignListItem,
    CampaignOverview,
    CampaignPage,
    CampaignSnapshot,
    CampaignStatus,
    ConsentReceiptView,
    CounterView,
    CreateCampaign,
    DeliveryDecision,
    DeliveryGateResult,
    DeliveryIntentView,
    DeliveryState,
    DriftReport,
    DueWorkResult,
    DueWorkTrigger,
    Observation,
    ObservationKind,
    ObservationResult,
    PageCursor,
    RecipientPage,
    RecipientStepStatus,
    RecipientStepView,
    RecipientStopReason,
    RecipientStopResult,
    RecipientView,
    Renderer,
    RenderRequest,
    RepairResult,
    ResponseFact,
    ReviseCampaign,
    SenderRequest,
    SenderResolver,
    StopRecipient,
    TimerIdentity,
    TimerOutput,
    TimerPort,
    UnsubscribeRequest,
    UnsubscribeResult,
    fingerprint,
)
from dotmac_campaigns.models import (
    Campaign,
    CampaignAudience,
    CampaignConsentReceipt,
    CampaignCounter,
    CampaignDeliveryIntent,
    CampaignObservation,
    CampaignRecipient,
    CampaignRecipientStep,
    CampaignRecipientStop,
    CampaignResponse,
    CampaignRevision,
    CampaignStep,
    CampaignUnsubscribeRequest,
)

CAMPAIGN_CATEGORY: Final[str] = "campaign"
DUE_EVENT_TYPE: Final[str] = "campaigns.recipient_step_due.v1"
# v2 carries only the dispatch id. v1 carried the address and content and is no
# longer emitted; this module never edits another module's outbox rows.
DELIVERY_EVENT_TYPE: Final[str] = "campaigns.delivery_intent.v2"
RESPONSE_EVENT_TYPE: Final[str] = "campaigns.response.v1"


class CampaignError(ValueError):
    """Base for fail-closed campaign contract errors."""


class CampaignNotFound(CampaignError):
    pass


class InvalidTransition(CampaignError):
    pass


class SnapshotImmutable(CampaignError):
    pass


class SequenceBlocked(CampaignError):
    pass


class DeliveryIntentNotFound(CampaignError):
    pass


# Kept for import compatibility with a2 callers; a3 never raises it.
class RepairNotPossible(CampaignError):
    pass


def _aware(name: str, value: datetime) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise CampaignError(f"{name} must be timezone-aware")


def _as_utc(value: datetime) -> datetime:
    """Restore SQLite's dropped offset at persistence boundaries."""

    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _campaign(
    db: Session, tenant_id: UUID, campaign_id: UUID, *, lock: bool = False
) -> Campaign:
    statement = select(Campaign).where(
        Campaign.tenant_id == tenant_id, Campaign.id == campaign_id
    )
    if lock:
        # Sessions run with autoflush off, so write pending state first and
        # refresh the identity-mapped row; otherwise a locked read can return
        # stale attributes.
        db.flush()
        statement = statement.with_for_update().execution_options(
            populate_existing=True
        )
    row = db.scalar(statement)
    if row is None:
        raise CampaignNotFound(f"campaign {campaign_id} was not found")
    return row


def _revision(db: Session, tenant_id: UUID, campaign: Campaign) -> CampaignRevision:
    revision: CampaignRevision | None = None
    if campaign.active_revision_id is not None:
        revision = db.scalar(
            select(CampaignRevision).where(
                CampaignRevision.tenant_id == tenant_id,
                CampaignRevision.id == campaign.active_revision_id,
            )
        )
    if revision is None:
        revision = db.scalar(
            select(CampaignRevision)
            .where(
                CampaignRevision.tenant_id == tenant_id,
                CampaignRevision.campaign_id == campaign.id,
            )
            .order_by(CampaignRevision.revision_number.desc())
            .limit(1)
        )
    if revision is None:
        raise CampaignError("campaign has no revision")
    return revision


def _steps(db: Session, tenant_id: UUID, revision_id: UUID) -> list[CampaignStep]:
    return list(
        db.scalars(
            select(CampaignStep)
            .where(
                CampaignStep.tenant_id == tenant_id,
                CampaignStep.revision_id == revision_id,
            )
            .order_by(CampaignStep.position)
        )
    )


def _step_identity(row: CampaignRecipientStep) -> TimerIdentity:
    return TimerIdentity(
        owner="campaigns",
        entity_kind="recipient_step",
        entity_id=str(row.id),
        purpose=f"delivery_due:{row.position}",
    )


def _address_hash(channel: str, address: str) -> str:
    normalized = normalize_address(channel, address)
    return hashlib.sha256(f"{channel}:{normalized}".encode()).hexdigest()


def _add_revision(
    db: Session,
    *,
    tenant_id: UUID,
    campaign: Campaign,
    command: CreateCampaign,
    revision_number: int,
    recorded_at: datetime,
) -> CampaignRevision:
    revision = CampaignRevision(
        tenant_id=tenant_id,
        campaign_id=campaign.id,
        revision_number=revision_number,
        kind=command.kind.value,
        channel=command.channel,
        timezone=command.timezone,
        send_window_start=command.send_window_start,
        send_window_end=command.send_window_end,
        created_at=recorded_at,
        sender_key=command.sender_key,
        delivery_expires_at=command.delivery_expires_at,
    )
    db.add(revision)
    db.flush()
    for item in command.steps:
        db.add(
            CampaignStep(
                tenant_id=tenant_id,
                campaign_id=campaign.id,
                revision_id=revision.id,
                position=item.position,
                delay_seconds=int(item.delay.total_seconds()),
                template_slug=item.template_slug,
                template_channel=item.template_channel,
                advance_on=sorted(state.value for state in item.advance_on),
                created_at=recorded_at,
            )
        )
    db.flush()
    return revision


def create_campaign(
    db: Session,
    *,
    tenant_id: UUID,
    command: CreateCampaign,
    idempotency_key: str,
    idempotency_expires_at: datetime,
    recorded_at: datetime,
) -> Campaign:
    _aware("recorded_at", recorded_at)
    _aware("idempotency_expires_at", idempotency_expires_at)

    def operation(session: Session) -> Mapping[str, object]:
        campaign = Campaign(
            tenant_id=tenant_id,
            code=command.code,
            name=command.name,
            status=CampaignStatus.DRAFT.value,
            scheduled_at=command.scheduled_at,
            evidence_expires_at=command.evidence_expires_at,
            pii_expires_at=command.pii_expires_at,
            created_at=recorded_at,
            updated_at=recorded_at,
        )
        session.add(campaign)
        session.flush()
        _add_revision(
            session,
            tenant_id=tenant_id,
            campaign=campaign,
            command=command,
            revision_number=1,
            recorded_at=recorded_at,
        )
        session.add(
            CampaignCounter(
                tenant_id=tenant_id,
                campaign_id=campaign.id,
                rebuilt_at=recorded_at,
                updated_at=recorded_at,
            )
        )
        session.flush()
        return {"campaign_id": str(campaign.id)}

    outcome = execute_once(
        db,
        tenant_id=tenant_id,
        scope="campaigns.create",
        key=idempotency_key,
        operation=operation,
        operation_name="campaigns.create_campaign",
        fingerprint=fingerprint_of(command.fingerprint_payload()),
        correlation_id=command.code,
        expires_at=idempotency_expires_at,
    )
    return _campaign(db, tenant_id, UUID(str(outcome.result["campaign_id"])))


def revise_campaign(
    db: Session,
    *,
    tenant_id: UUID,
    campaign_id: UUID,
    command: ReviseCampaign,
    idempotency_key: str,
    idempotency_expires_at: datetime,
    recorded_at: datetime,
) -> CampaignRevision:
    campaign = _campaign(db, tenant_id, campaign_id, lock=True)
    if campaign.status != CampaignStatus.DRAFT.value:
        raise SnapshotImmutable("a campaign can be revised only while draft")
    create = command.as_create(campaign.code)

    def operation(session: Session) -> Mapping[str, object]:
        latest = session.scalar(
            select(func.max(CampaignRevision.revision_number)).where(
                CampaignRevision.tenant_id == tenant_id,
                CampaignRevision.campaign_id == campaign_id,
            )
        )
        revision = _add_revision(
            session,
            tenant_id=tenant_id,
            campaign=campaign,
            command=create,
            revision_number=int(latest or 0) + 1,
            recorded_at=recorded_at,
        )
        campaign.name = command.name
        campaign.scheduled_at = command.scheduled_at
        campaign.evidence_expires_at = command.evidence_expires_at
        campaign.pii_expires_at = command.pii_expires_at
        campaign.updated_at = recorded_at
        session.flush()
        return {"revision_id": str(revision.id)}

    outcome = execute_once(
        db,
        tenant_id=tenant_id,
        scope="campaigns.revise",
        key=idempotency_key,
        operation=operation,
        fingerprint=fingerprint_of(create.fingerprint_payload()),
        expires_at=idempotency_expires_at,
    )
    revision = db.get(CampaignRevision, UUID(str(outcome.result["revision_id"])))
    if revision is None or revision.tenant_id != tenant_id:
        raise CampaignError("idempotent revision result is missing")
    return revision


def _consent_receipt(
    db: Session,
    *,
    tenant_id: UUID,
    campaign_id: UUID,
    recipient: CampaignRecipient,
    recipient_step_id: UUID | None,
    phase: str,
    evaluated_at: datetime,
    forced_reason: str | None = None,
) -> CampaignConsentReceipt:
    forced = forced_reason
    if forced is None and recipient.address is None:
        # A scrubbed address cannot be checked against suppression, so it must
        # never be reported as allowed.
        forced = "recipient_pii_scrubbed"
    policy_owner = "dotmac_campaigns" if forced is not None else "dotmac_kernel.consent"
    reason = forced
    if reason is None and recipient.address is not None:
        if not is_marketing(CAMPAIGN_CATEGORY):
            # The kernel honours a marketing-scoped unsubscribe only for a
            # registered category. Without it the check would answer "allowed"
            # for someone who unsubscribed, so refuse to decide at all.
            raise CampaignError(
                f"the {CAMPAIGN_CATEGORY!r} category is not registered as "
                "marketing; call register_marketing_categories at assembly "
                "start before any campaign consent decision"
            )
        reason = suppression_reason(
            db,
            tenant_id,
            channel=recipient.channel,
            address=recipient.address,
            category=CAMPAIGN_CATEGORY,
        )
    allowed = reason is None
    receipt_fingerprint = fingerprint(
        {
            "policy_owner": policy_owner,
            "recipient_id": recipient.id,
            "recipient_step_id": recipient_step_id,
            "phase": phase,
            "allowed": allowed,
            "reason": reason,
            "destination_hash": recipient.address_hash,
            "evaluated_at": evaluated_at,
        }
    )
    if recipient_step_id is not None:
        # Callers hold the campaign lock. Exact timer/transport redelivery
        # reuses the decision instead of violating the evaluation key or
        # manufacturing another receipt.
        previous = db.scalar(
            select(CampaignConsentReceipt).where(
                CampaignConsentReceipt.tenant_id == tenant_id,
                CampaignConsentReceipt.recipient_id == recipient.id,
                CampaignConsentReceipt.recipient_step_id == recipient_step_id,
                CampaignConsentReceipt.phase == phase,
                CampaignConsentReceipt.fingerprint == receipt_fingerprint,
            )
        )
        if previous is not None:
            return previous
    receipt = CampaignConsentReceipt(
        tenant_id=tenant_id,
        campaign_id=campaign_id,
        recipient_id=recipient.id,
        recipient_step_id=recipient_step_id,
        phase=phase,
        allowed=allowed,
        reason=reason,
        policy_owner=policy_owner,
        destination_hash=recipient.address_hash,
        fingerprint=receipt_fingerprint,
        evaluated_at=evaluated_at,
        created_at=evaluated_at,
    )
    db.add(receipt)
    db.flush()
    return receipt


def ingest_audience(
    db: Session,
    *,
    tenant_id: UUID,
    campaign_id: UUID,
    batch: AudienceBatch,
    idempotency_key: str,
    idempotency_expires_at: datetime,
    evaluated_at: datetime,
) -> AudienceIngestionResult:
    _aware("evaluated_at", evaluated_at)
    campaign = _campaign(db, tenant_id, campaign_id, lock=True)
    if campaign.status != CampaignStatus.DRAFT.value:
        raise SnapshotImmutable(
            "an audience can change only while the campaign is draft"
        )
    revision = _revision(db, tenant_id, campaign)
    for candidate in batch.candidates:
        if candidate.channel != revision.channel:
            raise CampaignError(
                f"candidate channel {candidate.channel!r} does not match "
                "campaign channel"
            )
    request_fingerprint = fingerprint(batch.fingerprint_payload())

    def operation(session: Session) -> Mapping[str, object]:
        audience = CampaignAudience(
            tenant_id=tenant_id,
            campaign_id=campaign_id,
            source_owner=batch.source_owner,
            source_version=batch.source_version,
            source_fingerprint=batch.source_fingerprint,
            eligibility_reason=batch.eligibility_reason,
            request_fingerprint=request_fingerprint,
            created_at=evaluated_at,
        )
        session.add(audience)
        session.flush()
        suppressed_count = 0
        for candidate in batch.candidates:
            address_hash = _address_hash(candidate.channel, candidate.address)
            snapshot_fingerprint = fingerprint(
                {
                    "source_owner": batch.source_owner,
                    "source_version": batch.source_version,
                    "source_subject_id": candidate.source_subject_id,
                    "channel": candidate.channel,
                    "address_hash": address_hash,
                    "context": dict(candidate.context),
                    "eligibility_reason": candidate.eligibility_reason,
                }
            )
            recipient = CampaignRecipient(
                tenant_id=tenant_id,
                campaign_id=campaign_id,
                audience_id=audience.id,
                source_owner=batch.source_owner,
                source_subject_id=candidate.source_subject_id,
                channel=candidate.channel,
                address=candidate.address,
                address_hash=address_hash,
                context=dict(candidate.context),
                eligibility_reason=candidate.eligibility_reason,
                snapshot_fingerprint=snapshot_fingerprint,
                pii_expires_at=campaign.pii_expires_at,
                created_at=evaluated_at,
            )
            session.add(recipient)
            session.flush()
            receipt = _consent_receipt(
                session,
                tenant_id=tenant_id,
                campaign_id=campaign_id,
                recipient=recipient,
                recipient_step_id=None,
                phase="audience",
                evaluated_at=evaluated_at,
            )
            if not receipt.allowed:
                suppressed_count += 1
        session.flush()
        return {
            "audience_id": str(audience.id),
            "created": len(batch.candidates),
            "eligible": len(batch.candidates) - suppressed_count,
            "suppressed": suppressed_count,
        }

    outcome = execute_once(
        db,
        tenant_id=tenant_id,
        scope="campaigns.ingest_audience",
        key=idempotency_key,
        operation=operation,
        fingerprint=request_fingerprint,
        correlation_id=str(campaign_id),
        expires_at=idempotency_expires_at,
    )
    rebuild_counters(
        db, tenant_id=tenant_id, campaign_id=campaign_id, rebuilt_at=evaluated_at
    )
    return AudienceIngestionResult(
        audience_id=UUID(str(outcome.result["audience_id"])),
        created=int(str(outcome.result["created"])),
        eligible=int(str(outcome.result["eligible"])),
        suppressed=int(str(outcome.result["suppressed"])),
        replayed=outcome.replayed,
    )


def _audience_suppressed_ids(
    db: Session, tenant_id: UUID, campaign_id: UUID
) -> set[UUID]:
    """Recipients refused when the audience was built; one query, no loop."""

    return set(
        db.scalars(
            select(CampaignConsentReceipt.recipient_id)
            .where(
                CampaignConsentReceipt.tenant_id == tenant_id,
                CampaignConsentReceipt.campaign_id == campaign_id,
                CampaignConsentReceipt.phase == "audience",
                CampaignConsentReceipt.allowed.is_(False),
            )
            .distinct()
        )
    )


def schedule_campaign(
    db: Session,
    *,
    tenant_id: UUID,
    campaign_id: UUID,
    timers: TimerPort,
    idempotency_key: str,
    idempotency_expires_at: datetime,
    recorded_at: datetime,
) -> Campaign:
    _aware("recorded_at", recorded_at)

    def operation(session: Session) -> Mapping[str, object]:
        campaign = _campaign(session, tenant_id, campaign_id, lock=True)
        if campaign.status != CampaignStatus.DRAFT.value:
            raise InvalidTransition(
                f"cannot schedule a campaign in {campaign.status!r} state"
            )
        revision = _revision(session, tenant_id, campaign)
        if revision.delivery_expires_at is not None and recorded_at >= _as_utc(
            revision.delivery_expires_at
        ):
            raise InvalidTransition("campaign delivery deadline has passed")
        recipients = list(
            session.scalars(
                select(CampaignRecipient).where(
                    CampaignRecipient.tenant_id == tenant_id,
                    CampaignRecipient.campaign_id == campaign_id,
                )
            )
        )
        if not recipients:
            raise InvalidTransition("a campaign needs an audience before scheduling")
        first_step = _steps(session, tenant_id, revision.id)[0]
        revision.frozen_at = recorded_at
        for row in session.scalars(
            select(CampaignStep).where(
                CampaignStep.tenant_id == tenant_id,
                CampaignStep.revision_id == revision.id,
            )
        ):
            row.frozen_at = recorded_at
        for audience in session.scalars(
            select(CampaignAudience).where(
                CampaignAudience.tenant_id == tenant_id,
                CampaignAudience.campaign_id == campaign_id,
            )
        ):
            audience.frozen_at = recorded_at
        for recipient in recipients:
            recipient.frozen_at = recorded_at
        session.flush()

        campaign.active_revision_id = revision.id
        campaign.status = CampaignStatus.SCHEDULED.value
        campaign.updated_at = recorded_at
        refused = _audience_suppressed_ids(session, tenant_id, campaign_id)
        created_steps = 0
        for recipient in recipients:
            if recipient.id in refused:
                continue
            due_at = _as_utc(campaign.scheduled_at)
            recipient_step = CampaignRecipientStep(
                tenant_id=tenant_id,
                campaign_id=campaign_id,
                recipient_id=recipient.id,
                step_id=first_step.id,
                position=0,
                status=RecipientStepStatus.SCHEDULED.value,
                delivery_state=DeliveryState.PENDING.value,
                due_at=due_at,
                created_at=recorded_at,
                updated_at=recorded_at,
            )
            session.add(recipient_step)
            session.flush()
            scheduled = timers.schedule(
                session,
                tenant_id=tenant_id,
                identity=_step_identity(recipient_step),
                due_at=due_at,
                output=TimerOutput(DUE_EVENT_TYPE),
                recorded_at=recorded_at,
                expires_at=_as_utc(campaign.evidence_expires_at),
            )
            recipient_step.timer_generation = scheduled.generation
            created_steps += 1
        session.flush()
        return {"campaign_id": str(campaign.id), "steps": created_steps}

    outcome = execute_once(
        db,
        tenant_id=tenant_id,
        scope="campaigns.schedule",
        key=idempotency_key,
        operation=operation,
        fingerprint=fingerprint_of({"campaign_id": campaign_id}),
        correlation_id=str(campaign_id),
        expires_at=idempotency_expires_at,
    )
    campaign = _campaign(db, tenant_id, UUID(str(outcome.result["campaign_id"])))
    rebuild_counters(
        db, tenant_id=tenant_id, campaign_id=campaign_id, rebuilt_at=recorded_at
    )
    # A schedule with no eligible recipient has nothing left to progress.
    reconcile_campaign(
        db, tenant_id=tenant_id, campaign_id=campaign_id, reconciled_at=recorded_at
    )
    return campaign


def next_send_at(
    candidate: datetime,
    *,
    timezone: str,
    window_start: time,
    window_end: time,
) -> datetime:
    """Return candidate when inside the window, otherwise its next opening.

    Equal bounds preserve Sub parity: they mean the whole day. A start later
    than the end is a window crossing midnight.
    """
    _aware("candidate", candidate)
    try:
        zone = ZoneInfo(timezone)
    except ZoneInfoNotFoundError as exc:
        raise CampaignError(f"unknown campaign timezone {timezone!r}") from exc
    local = candidate.astimezone(zone)
    current = local.timetz().replace(tzinfo=None)
    if window_start == window_end:
        return candidate
    if window_start < window_end:
        if window_start <= current < window_end:
            return candidate
        opening_date = (
            local.date() if current < window_start else local.date() + timedelta(days=1)
        )
    else:
        if current >= window_start or current < window_end:
            return candidate
        opening_date = local.date()
    opening = datetime.combine(opening_date, window_start, tzinfo=zone)
    return opening.astimezone(UTC)


# Lock order everywhere: campaign -> recipient step -> intent -> counter -> timer
# -> idempotency/outbox rows. Callers find ids with an unlocked read, lock the
# campaign, then re-read the step and intent here; nothing decided from the
# unlocked read survives the lock.


def _lock_step(
    db: Session, tenant_id: UUID, step_id: UUID
) -> CampaignRecipientStep | None:
    db.flush()
    return db.scalar(
        select(CampaignRecipientStep)
        .where(
            CampaignRecipientStep.tenant_id == tenant_id,
            CampaignRecipientStep.id == step_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def _lock_intent(
    db: Session, tenant_id: UUID, intent_id: UUID
) -> CampaignDeliveryIntent | None:
    db.flush()
    return db.scalar(
        select(CampaignDeliveryIntent)
        .where(
            CampaignDeliveryIntent.tenant_id == tenant_id,
            CampaignDeliveryIntent.id == intent_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def _recipient_step_for_trigger(
    db: Session, tenant_id: UUID, trigger: DueWorkTrigger
) -> CampaignRecipientStep:
    """Locate the step for a trigger; the caller locks it after the campaign."""

    if (
        trigger.identity.owner != "campaigns"
        or trigger.identity.entity_kind != "recipient_step"
    ):
        raise SequenceBlocked("due-work identity is not owned by campaigns")
    try:
        recipient_step_id = UUID(trigger.identity.entity_id)
    except ValueError as exc:
        raise SequenceBlocked("due-work recipient-step identity is invalid") from exc
    row = db.scalar(
        select(CampaignRecipientStep).where(
            CampaignRecipientStep.tenant_id == tenant_id,
            CampaignRecipientStep.id == recipient_step_id,
        )
    )
    if row is None:
        raise SequenceBlocked("due-work recipient step does not exist")
    if trigger.identity.purpose != f"delivery_due:{row.position}":
        raise SequenceBlocked("due-work purpose does not match the recipient step")
    return row


def _predecessor(
    db: Session, tenant_id: UUID, row: CampaignRecipientStep
) -> CampaignRecipientStep | None:
    if row.position == 0:
        return None
    return db.scalar(
        select(CampaignRecipientStep)
        .where(
            CampaignRecipientStep.tenant_id == tenant_id,
            CampaignRecipientStep.recipient_id == row.recipient_id,
            CampaignRecipientStep.position == row.position - 1,
        )
        .execution_options(populate_existing=True)
    )


def _delivery_payload(intent: CampaignDeliveryIntent) -> dict[str, object]:
    """The v2 event is a pointer only: no address, content or sender text.

    Tenant and correlation travel in the outbox envelope. Content leaves through
    the delivery gate's return value, in process, when the decision is allowed.
    """

    return {"dispatch_id": str(intent.dispatch_id)}


_OPEN_BEFORE_PUBLISH: Final[frozenset[str]] = frozenset(
    {RecipientStepStatus.SCHEDULED.value, RecipientStepStatus.DEFERRED.value}
)
_DELIVERED_STATES: Final[frozenset[str]] = frozenset(
    {DeliveryState.DELIVERED.value, DeliveryState.COMPLAINT.value}
)
_FAILED_STATES: Final[frozenset[str]] = frozenset(
    {
        DeliveryState.FAILED.value,
        DeliveryState.REJECTED.value,
        DeliveryState.BOUNCED.value,
    }
)
_DELIVERY_PRECEDENCE: Final[dict[str, int]] = {
    DeliveryState.PENDING.value: 0,
    DeliveryState.INTENT_PUBLISHED.value: 10,
    DeliveryState.ACCEPTED.value: 20,
    DeliveryState.FAILED.value: 30,
    DeliveryState.REJECTED.value: 30,
    DeliveryState.DELIVERED.value: 40,
    DeliveryState.BOUNCED.value: 50,
    DeliveryState.SUPPRESSED.value: 50,
    DeliveryState.CANCELLED.value: 50,
    DeliveryState.COMPLAINT.value: 60,
}
_RESOLVED_DELIVERY: Final[frozenset[str]] = frozenset(
    {
        DeliveryState.FAILED.value,
        DeliveryState.REJECTED.value,
        DeliveryState.DELIVERED.value,
        DeliveryState.BOUNCED.value,
        DeliveryState.SUPPRESSED.value,
        DeliveryState.CANCELLED.value,
        DeliveryState.COMPLAINT.value,
    }
)
# An observation never rewrites a refusal or a cancellation.
_PROTECTED_STATES: Final[frozenset[str]] = frozenset(
    {DeliveryState.SUPPRESSED.value, DeliveryState.CANCELLED.value}
)


def _permits(definition: CampaignStep, state: str) -> bool:
    """Whether a predecessor in ``state`` lets this step proceed.

    An accepted-only rule is satisfied by a later delivered receipt: delivered
    implies the transport had accepted the message.
    """

    advance = set(definition.advance_on)
    return state in advance or (
        state == DeliveryState.DELIVERED.value
        and DeliveryState.ACCEPTED.value in advance
    )


def _contribution(step: CampaignRecipientStep) -> dict[str, int]:
    """Exactly what one step adds to the per-step counters."""

    state = step.delivery_state
    return {
        "pending": int(step.resolved_at is None),
        "accepted": int(state == DeliveryState.ACCEPTED.value),
        "delivered": int(state in _DELIVERED_STATES),
        "failed": int(state in _FAILED_STATES),
        "opened": int(step.first_opened_at is not None),
        "clicked": int(step.first_clicked_at is not None),
        "replied": int(step.first_replied_at is not None),
    }


def _difference(before: Mapping[str, int], after: Mapping[str, int]) -> dict[str, int]:
    return {
        name: after[name] - before[name]
        for name in after
        if after[name] != before[name]
    }


def _bump_counters(
    db: Session,
    *,
    tenant_id: UUID,
    campaign_id: UUID,
    delta: Mapping[str, int],
    at: datetime,
) -> CampaignCounter:
    """Apply a constant-cost delta under the campaign lock.

    The counter is a trigger for completion checks, never the authority;
    ``rebuild_counters`` stays as the repair.
    """

    db.flush()
    counter = db.scalar(
        select(CampaignCounter)
        .where(
            CampaignCounter.tenant_id == tenant_id,
            CampaignCounter.campaign_id == campaign_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if counter is None:
        return rebuild_counters(
            db, tenant_id=tenant_id, campaign_id=campaign_id, rebuilt_at=at
        )
    for name, amount in delta.items():
        setattr(counter, name, int(getattr(counter, name)) + amount)
    counter.updated_at = at
    db.flush()
    return counter


def _later_definitions(
    db: Session, tenant_id: UUID, step_id: UUID, position: int
) -> list[CampaignStep]:
    """Step definitions after ``position`` in the same revision, one query."""

    current = aliased(CampaignStep)
    return list(
        db.scalars(
            select(CampaignStep)
            .join(
                current,
                and_(
                    current.tenant_id == CampaignStep.tenant_id,
                    current.revision_id == CampaignStep.revision_id,
                ),
            )
            .where(
                current.tenant_id == tenant_id,
                current.id == step_id,
                CampaignStep.position > position,
            )
            .order_by(CampaignStep.position)
        )
    )


def _materialize_chain(
    db: Session,
    *,
    campaign: Campaign,
    current: CampaignRecipientStep,
    timers: TimerPort | None,
    at: datetime,
    skip: bool,
    definitions: list[CampaignStep] | None = None,
) -> int:
    """Write the successor after ``current``; return how many were scheduled.

    A successor is scheduled only when the predecessor state is permitted, the
    recipient is not stopped and the campaign is neither cancelled nor
    completed. Otherwise the whole remaining chain is written as skipped, so a
    refused recipient still reaches a terminal row at the last position.
    """

    tenant_id = campaign.tenant_id
    if definitions is None:
        definitions = _later_definitions(
            db, tenant_id, current.step_id, current.position
        )
    if not definitions:
        return 0
    existing = set(
        db.scalars(
            select(CampaignRecipientStep.position).where(
                CampaignRecipientStep.tenant_id == tenant_id,
                CampaignRecipientStep.recipient_id == current.recipient_id,
                CampaignRecipientStep.position > current.position,
            )
        )
    )
    skipping = (
        skip
        or campaign.status
        in {CampaignStatus.CANCELLED.value, CampaignStatus.COMPLETED.value}
        or db.get(CampaignRecipientStop, (tenant_id, current.recipient_id)) is not None
    )
    previous_state = current.delivery_state
    scheduled = 0
    for definition in definitions:
        if definition.position in existing:
            break
        permitted = not skipping and _permits(definition, previous_state)
        due_at = at + timedelta(seconds=definition.delay_seconds)
        successor = CampaignRecipientStep(
            tenant_id=tenant_id,
            campaign_id=current.campaign_id,
            recipient_id=current.recipient_id,
            step_id=definition.id,
            position=definition.position,
            status=(
                RecipientStepStatus.SCHEDULED.value
                if permitted
                else RecipientStepStatus.SKIPPED_PREDECESSOR.value
            ),
            delivery_state=(
                DeliveryState.PENDING.value
                if permitted
                else DeliveryState.CANCELLED.value
            ),
            due_at=due_at,
            resolved_at=None if permitted else at,
            created_at=at,
            updated_at=at,
        )
        db.add(successor)
        db.flush()
        if permitted:
            if timers is None:
                raise CampaignError("scheduling a successor needs a timer port")
            timer = timers.schedule(
                db,
                tenant_id=tenant_id,
                identity=_step_identity(successor),
                due_at=due_at,
                output=TimerOutput(DUE_EVENT_TYPE),
                recorded_at=at,
                expires_at=_as_utc(campaign.evidence_expires_at),
            )
            successor.timer_generation = timer.generation
            db.flush()
            scheduled += 1
            break
        skipping = True
        previous_state = successor.delivery_state
    return scheduled


def _settle_step(
    db: Session,
    *,
    campaign: Campaign,
    step: CampaignRecipientStep,
    status: RecipientStepStatus,
    delivery_state: DeliveryState,
    at: datetime,
    timers: TimerPort | None = None,
    refusal: bool = False,
    skip_chain: bool = False,
    before: Mapping[str, int] | None = None,
    definitions: list[CampaignStep] | None = None,
    recorded_at: datetime | None = None,
) -> bool:
    """The only code that sets ``resolved_at`` outside bulk cancel.

    Returns False and changes nothing when the step is already settled, or when
    a refusal meets a message the transport already accepted. ``refusal`` also
    forces the whole remaining chain to be skipped whatever an ``advance_on``
    rule says. ``timers`` may be None only on refusal paths. ``at`` is the fact's
    time (resolution and the successor's due time); ``recorded_at`` stamps the
    counter and completion, so a skewed provider clock cannot rewrite them.
    """

    if step.resolved_at is not None:
        return False
    if refusal and step.delivery_state == DeliveryState.ACCEPTED.value:
        return False
    tenant_id = campaign.tenant_id
    start = dict(before) if before is not None else _contribution(step)
    step.status = status.value
    step.delivery_state = delivery_state.value
    step.resolved_at = at
    step.updated_at = at
    db.flush()
    delta = _difference(start, _contribution(step))
    if delivery_state is DeliveryState.SUPPRESSED:
        # `suppressed` counts recipients, not steps.
        other = db.scalar(
            select(CampaignRecipientStep.id)
            .where(
                CampaignRecipientStep.tenant_id == tenant_id,
                CampaignRecipientStep.recipient_id == step.recipient_id,
                CampaignRecipientStep.id != step.id,
                CampaignRecipientStep.delivery_state == DeliveryState.SUPPRESSED.value,
            )
            .limit(1)
        )
        if other is None:
            delta["suppressed"] = 1
    scheduled = _materialize_chain(
        db,
        campaign=campaign,
        current=step,
        timers=timers,
        at=at,
        skip=refusal or skip_chain,
        definitions=definitions,
    )
    if scheduled:
        delta["pending"] = delta.get("pending", 0) + scheduled
    stamp = recorded_at or at
    counter = _bump_counters(
        db, tenant_id=tenant_id, campaign_id=campaign.id, delta=delta, at=stamp
    )
    if counter.pending == 0:
        _reconcile_locked(db, campaign=campaign, reconciled_at=stamp)
    return True


def _accepted_settles(
    db: Session,
    *,
    tenant_id: UUID,
    step: CampaignRecipientStep,
    definitions: list[CampaignStep],
) -> bool:
    """Whether an `accepted` receipt alone completes this step."""

    if not definitions:
        return True
    if DeliveryState.ACCEPTED.value in definitions[0].advance_on:
        return True
    return db.get(CampaignRecipientStop, (tenant_id, step.recipient_id)) is not None


def accept_due_work(
    db: Session,
    *,
    tenant_id: UUID,
    trigger: DueWorkTrigger,
    timers: TimerPort,
    renderer: Renderer,
    senders: SenderResolver,
    idempotency_key: str,
    idempotency_expires_at: datetime,
    accepted_at: datetime,
) -> DueWorkResult:
    _aware("accepted_at", accepted_at)
    located = _recipient_step_for_trigger(db, tenant_id, trigger)
    campaign = _campaign(db, tenant_id, located.campaign_id, lock=True)
    row = _lock_step(db, tenant_id, located.id)
    if row is None:
        raise SequenceBlocked("due-work recipient step does not exist")
    if campaign.status == CampaignStatus.CANCELLED.value:
        return DueWorkResult(row.id, "cancelled")
    if db.get(CampaignRecipientStop, (tenant_id, row.recipient_id)) is not None:
        # A redelivered trigger may arrive after the message was published;
        # the delivery gate owns those rows, so only unpublished work settles.
        if row.status in _OPEN_BEFORE_PUBLISH:
            _settle_step(
                db,
                campaign=campaign,
                step=row,
                status=RecipientStepStatus.CANCELLED,
                delivery_state=DeliveryState.CANCELLED,
                at=accepted_at,
                timers=timers,
                refusal=True,
            )
        return DueWorkResult(row.id, "campaign_recipient_stopped")
    if campaign.status == CampaignStatus.PAUSED.value:
        return DueWorkResult(row.id, "paused")
    # A refusal can complete the campaign, and an exact redelivery of that same
    # trigger must still answer; so a completed campaign accepts only a trigger
    # whose step is already settled.
    replaying_settled = (
        campaign.status == CampaignStatus.COMPLETED.value
        and row.resolved_at is not None
    )
    if not replaying_settled and campaign.status not in {
        CampaignStatus.SCHEDULED.value,
        CampaignStatus.SENDING.value,
    }:
        raise InvalidTransition(
            f"campaign cannot accept due work while {campaign.status}"
        )
    step = db.scalar(
        select(CampaignStep).where(
            CampaignStep.tenant_id == tenant_id, CampaignStep.id == row.step_id
        )
    )
    predecessor: CampaignRecipientStep | None = None
    if row.position > 0:
        predecessor = _predecessor(db, tenant_id, row)
        if predecessor is None or predecessor.resolved_at is None:
            raise SequenceBlocked("an unresolved predecessor blocks this step")
    acceptance = timers.accept(
        db,
        tenant_id=tenant_id,
        trigger=trigger,
        accepted_at=accepted_at,
    )
    if not acceptance.current:
        return DueWorkResult(row.id, acceptance.reason, replayed=acceptance.replayed)
    recipient = db.scalar(
        select(CampaignRecipient)
        .where(
            CampaignRecipient.tenant_id == tenant_id,
            CampaignRecipient.id == row.recipient_id,
        )
        .execution_options(populate_existing=True)
    )
    if recipient is None or step is None:
        raise CampaignError("recipient-step snapshot is incomplete")
    snapshot_recipient: CampaignRecipient = recipient
    step_definition: CampaignStep = step
    awaiting_publication = row.status in _OPEN_BEFORE_PUBLISH
    if (
        predecessor is not None
        and awaiting_publication
        and not _permits(step_definition, predecessor.delivery_state)
    ):
        # The predecessor settled but no longer permits this step (for example
        # it bounced after the follow-up was scheduled). The timer already
        # attested this trigger is current, so the skip is safe to record.
        _settle_step(
            db,
            campaign=campaign,
            step=row,
            status=RecipientStepStatus.SKIPPED_PREDECESSOR,
            delivery_state=DeliveryState.CANCELLED,
            at=accepted_at,
            timers=timers,
            refusal=True,
        )
        return DueWorkResult(
            row.id, "predecessor_not_permitted", replayed=acceptance.replayed
        )

    revision = _revision(db, tenant_id, campaign)
    due = next_send_at(
        accepted_at,
        timezone=revision.timezone,
        window_start=revision.send_window_start,
        window_end=revision.send_window_end,
    )

    def refuse(reason: str, status: str) -> DueWorkResult:
        _consent_receipt(
            db,
            tenant_id=tenant_id,
            campaign_id=campaign.id,
            recipient=snapshot_recipient,
            recipient_step_id=row.id,
            phase="delayed_step",
            evaluated_at=accepted_at,
            forced_reason=reason,
        )
        # A replayed trigger may arrive after a real delivery, or after the
        # message was handed to transport; the delivery gate owns those rows.
        if awaiting_publication:
            _settle_step(
                db,
                campaign=campaign,
                step=row,
                status=RecipientStepStatus.SUPPRESSED,
                delivery_state=DeliveryState.SUPPRESSED,
                at=accepted_at,
                timers=timers,
                refusal=True,
            )
        return DueWorkResult(row.id, status, replayed=acceptance.replayed)

    if revision.delivery_expires_at is not None and due >= _as_utc(
        revision.delivery_expires_at
    ):
        # The timer has already attested this trigger is current. Stale timer
        # generations never reach this mutation, even after the deadline.
        if accepted_at >= _as_utc(revision.delivery_expires_at):
            return refuse("campaign_delivery_expired", "expired")
        return refuse("campaign_delivery_window_closed", "delivery_window_closed")
    if due > accepted_at and awaiting_publication:
        scheduled = timers.schedule(
            db,
            tenant_id=tenant_id,
            identity=_step_identity(row),
            due_at=due,
            output=TimerOutput(DUE_EVENT_TYPE),
            recorded_at=accepted_at,
            expires_at=_as_utc(campaign.evidence_expires_at),
        )
        row.status = RecipientStepStatus.DEFERRED.value
        row.due_at = due
        row.timer_generation = scheduled.generation
        row.updated_at = accepted_at
        db.flush()
        return DueWorkResult(row.id, "deferred", next_due_at=due)

    if awaiting_publication:
        if snapshot_recipient.address is None:
            return refuse("recipient_pii_scrubbed", "recipient_pii_scrubbed")
        consent = _consent_receipt(
            db,
            tenant_id=tenant_id,
            campaign_id=campaign.id,
            recipient=snapshot_recipient,
            recipient_step_id=row.id,
            phase="delayed_step",
            evaluated_at=accepted_at,
        )
        if not consent.allowed:
            _settle_step(
                db,
                campaign=campaign,
                step=row,
                status=RecipientStepStatus.SUPPRESSED,
                delivery_state=DeliveryState.SUPPRESSED,
                at=accepted_at,
                timers=timers,
                refusal=True,
            )
            return DueWorkResult(row.id, "suppressed")
    elif (
        db.scalar(
            select(CampaignDeliveryIntent.id).where(
                CampaignDeliveryIntent.tenant_id == tenant_id,
                CampaignDeliveryIntent.recipient_step_id == row.id,
            )
        )
        is None
    ):
        return DueWorkResult(row.id, "already_settled", replayed=acceptance.replayed)

    def operation(session: Session) -> Mapping[str, object]:
        existing = session.scalar(
            select(CampaignDeliveryIntent).where(
                CampaignDeliveryIntent.tenant_id == tenant_id,
                CampaignDeliveryIntent.recipient_step_id == row.id,
            )
        )
        if existing is not None:
            return {
                "recipient_step_id": str(row.id),
                "delivery_intent_id": str(existing.id),
                "dispatch_id": str(existing.dispatch_id),
                "status": "intent_published",
            }
        rendered = renderer.render(
            RenderRequest(
                tenant_id=tenant_id,
                template_slug=step_definition.template_slug,
                channel=step_definition.template_channel,
                context=dict(snapshot_recipient.context),
            )
        )
        if rendered.html is not None and snapshot_recipient.channel != "email":
            raise CampaignError("an HTML part is valid only for the email channel")
        sender = senders.resolve(
            SenderRequest(
                tenant_id=tenant_id,
                channel=revision.channel,
                sender_key=revision.sender_key,
            )
        )
        dispatch_id = uuid.uuid4()
        fingerprint_input: dict[str, object] = {
            "campaign_id": campaign.id,
            "recipient_step_id": row.id,
            "recipient_snapshot": snapshot_recipient.snapshot_fingerprint,
            "sender": sender.fingerprint_sha256,
            "rendered": rendered.fingerprint_sha256,
        }
        if rendered.html is not None:
            # Text-only intents keep the exact a2 fingerprint input.
            fingerprint_input["html_sha256"] = hashlib.sha256(
                rendered.html.encode("utf-8")
            ).hexdigest()
        # Allocate the domain fact first so the outbox event can point at it;
        # both rows still flush in this one caller transaction.
        placeholder_outbox_id = uuid.uuid4()
        intent = CampaignDeliveryIntent(
            tenant_id=tenant_id,
            campaign_id=campaign.id,
            recipient_step_id=row.id,
            dispatch_id=dispatch_id,
            request_fingerprint=fingerprint(fingerprint_input),
            channel=snapshot_recipient.channel,
            address=snapshot_recipient.address,
            address_hash=snapshot_recipient.address_hash,
            sender_key=sender.sender_key,
            sender_address=sender.address,
            sender_display_name=sender.display_name,
            sender_fingerprint=sender.fingerprint_sha256,
            template_revision=rendered.template_revision,
            rendered_subject=rendered.subject,
            rendered_body=rendered.body,
            rendered_html=rendered.html,
            rendered_fingerprint=rendered.fingerprint_sha256,
            outbox_event_id=placeholder_outbox_id,
            published_at=accepted_at,
            pii_expires_at=campaign.pii_expires_at,
            created_at=accepted_at,
        )
        session.add(intent)
        session.flush()
        outbox = enqueue_event(
            session,
            tenant_id=tenant_id,
            event_type=DELIVERY_EVENT_TYPE,
            payload=_delivery_payload(intent),
            correlation_id=str(dispatch_id),
        )
        intent.outbox_event_id = outbox.id
        row.status = RecipientStepStatus.INTENT_PUBLISHED.value
        row.delivery_state = DeliveryState.INTENT_PUBLISHED.value
        row.updated_at = accepted_at
        campaign.status = CampaignStatus.SENDING.value
        campaign.started_at = campaign.started_at or accepted_at
        campaign.updated_at = accepted_at
        session.flush()
        _bump_counters(
            session,
            tenant_id=tenant_id,
            campaign_id=campaign.id,
            delta={"intents_published": 1},
            at=accepted_at,
        )
        return {
            "recipient_step_id": str(row.id),
            "delivery_intent_id": str(intent.id),
            "dispatch_id": str(intent.dispatch_id),
            "status": "intent_published",
        }

    outcome = execute_once(
        db,
        tenant_id=tenant_id,
        scope="campaigns.accept_due_work",
        key=idempotency_key,
        operation=operation,
        fingerprint=fingerprint_of(
            {
                "timer_id": trigger.timer_id,
                "generation": trigger.generation,
                "recipient_step_id": row.id,
            }
        ),
        correlation_id=str(row.id),
        expires_at=idempotency_expires_at,
    )
    return DueWorkResult(
        recipient_step_id=UUID(str(outcome.result["recipient_step_id"])),
        status=str(outcome.result["status"]),
        delivery_intent_id=UUID(str(outcome.result["delivery_intent_id"])),
        dispatch_id=UUID(str(outcome.result["dispatch_id"])),
        replayed=outcome.replayed,
    )


def stop_recipient(
    db: Session, *, tenant_id: UUID, command: StopRecipient
) -> RecipientStopResult:
    """Keep the first stop for this enrollment and serialize with admission."""
    recipient = db.scalar(
        select(CampaignRecipient).where(
            CampaignRecipient.tenant_id == tenant_id,
            CampaignRecipient.id == command.recipient_id,
        )
    )
    if recipient is None:
        raise CampaignNotFound("campaign recipient was not found")
    campaign = _campaign(db, tenant_id, recipient.campaign_id, lock=True)
    existing = db.get(CampaignRecipientStop, (tenant_id, recipient.id))
    if existing is not None:
        return RecipientStopResult(
            RecipientStopReason(existing.reason), existing.recorded_at, True
        )
    db.add(
        CampaignRecipientStop(
            tenant_id=tenant_id,
            recipient_id=recipient.id,
            reason=command.reason.value,
            source_owner=command.source_owner,
            source_event_id=command.source_event_id,
            recorded_at=command.recorded_at,
        )
    )
    # A step the transport accepted is waiting for a receipt that may never
    # matter now; the stop settles it so the campaign can finish.
    db.flush()
    waiting = list(
        db.scalars(
            select(CampaignRecipientStep)
            .where(
                CampaignRecipientStep.tenant_id == tenant_id,
                CampaignRecipientStep.recipient_id == recipient.id,
                CampaignRecipientStep.resolved_at.is_(None),
                CampaignRecipientStep.delivery_state == DeliveryState.ACCEPTED.value,
            )
            .order_by(CampaignRecipientStep.position)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    )
    for step in waiting:
        _settle_step(
            db,
            campaign=campaign,
            step=step,
            status=RecipientStepStatus.RESOLVED,
            delivery_state=DeliveryState.ACCEPTED,
            at=command.recorded_at,
            skip_chain=True,
        )
    return RecipientStopResult(command.reason, command.recorded_at, False)


def authorize_delivery(
    db: Session,
    *,
    tenant_id: UUID,
    dispatch_id: UUID,
    evaluated_at: datetime,
) -> DeliveryGateResult:
    """Final gate called immediately before provider transport.

    Publication is not permission to deliver. The decision is allowed, refused
    or held; only an allowed decision carries the message, and a held decision
    is published again, with the same dispatch id, when the campaign resumes.
    """
    _aware("evaluated_at", evaluated_at)
    located = db.scalar(
        select(CampaignDeliveryIntent).where(
            CampaignDeliveryIntent.tenant_id == tenant_id,
            CampaignDeliveryIntent.dispatch_id == dispatch_id,
        )
    )
    if located is None:
        raise DeliveryIntentNotFound(f"dispatch {dispatch_id} was not found")
    campaign = _campaign(db, tenant_id, located.campaign_id, lock=True)
    step = _lock_step(db, tenant_id, located.recipient_step_id)
    if step is None:
        raise DeliveryIntentNotFound("delivery intent lost its recipient evidence")
    intent = _lock_intent(db, tenant_id, located.id)
    recipient = db.scalar(
        select(CampaignRecipient)
        .where(
            CampaignRecipient.tenant_id == tenant_id,
            CampaignRecipient.id == step.recipient_id,
        )
        .execution_options(populate_existing=True)
    )
    if intent is None or recipient is None:
        raise DeliveryIntentNotFound("delivery intent lost its recipient evidence")

    def receipt_for(reason: str | None) -> CampaignConsentReceipt:
        return _consent_receipt(
            db,
            tenant_id=tenant_id,
            campaign_id=campaign.id,
            recipient=recipient,
            recipient_step_id=step.id,
            phase="delivery",
            evaluated_at=evaluated_at,
            forced_reason=reason,
        )

    def refused(
        reason: str | None, receipt: CampaignConsentReceipt | None
    ) -> DeliveryGateResult:
        return DeliveryGateResult(
            dispatch_id=dispatch_id,
            allowed=False,
            reason=reason,
            consent_receipt_id=receipt.id if receipt is not None else None,
            decision=DeliveryDecision.REFUSED,
        )

    def settle_refusal() -> None:
        _settle_step(
            db,
            campaign=campaign,
            step=step,
            status=RecipientStepStatus.SUPPRESSED,
            delivery_state=DeliveryState.SUPPRESSED,
            at=evaluated_at,
            refusal=True,
        )

    forced_reason: str | None = None
    if campaign.status == CampaignStatus.CANCELLED.value:
        forced_reason = "campaign_cancelled"
    elif db.get(CampaignRecipientStop, (tenant_id, recipient.id)) is not None:
        forced_reason = "campaign_recipient_stopped"
    else:
        revision = _revision(db, tenant_id, campaign)
        if revision.delivery_expires_at is not None and evaluated_at >= _as_utc(
            revision.delivery_expires_at
        ):
            forced_reason = "campaign_delivery_expired"
    # Settled, or accepted by transport and waiting: the message already left or
    # the fact is final, so the gate never rewrites it.
    transported = (
        step.resolved_at is not None
        or step.delivery_state == DeliveryState.ACCEPTED.value
    )
    if transported:
        if forced_reason is None:
            return refused("dispatch_already_settled", None)
        receipt = receipt_for(forced_reason)
        db.flush()
        return refused(receipt.reason, receipt)
    if forced_reason is not None:
        receipt = receipt_for(forced_reason)
        settle_refusal()
        db.flush()
        return refused(receipt.reason, receipt)
    if (
        recipient.address is None
        or intent.address is None
        or intent.rendered_body is None
    ):
        receipt = receipt_for("recipient_pii_scrubbed")
        settle_refusal()
        db.flush()
        return refused(receipt.reason, receipt)
    if campaign.status == CampaignStatus.PAUSED.value:
        if step.status == RecipientStepStatus.INTENT_PUBLISHED.value:
            step.status = RecipientStepStatus.DELIVERY_HELD.value
            step.updated_at = evaluated_at
        db.flush()
        return DeliveryGateResult(
            dispatch_id=dispatch_id,
            allowed=False,
            reason="campaign_paused",
            consent_receipt_id=None,
            decision=DeliveryDecision.HELD,
        )
    receipt = receipt_for(None)
    if not receipt.allowed:
        settle_refusal()
        db.flush()
        return refused(receipt.reason, receipt)
    db.flush()
    return DeliveryGateResult(
        dispatch_id=dispatch_id,
        allowed=True,
        reason=None,
        consent_receipt_id=receipt.id,
        decision=DeliveryDecision.ALLOWED,
        message=AuthorizedDelivery(
            channel=intent.channel,
            address=intent.address,
            address_hash=intent.address_hash,
            sender_key=intent.sender_key,
            sender_address=intent.sender_address,
            sender_display_name=intent.sender_display_name,
            subject=intent.rendered_subject,
            body=intent.rendered_body,
            html=intent.rendered_html,
            template_revision=intent.template_revision,
        ),
    )


def delivery_intent(
    db: Session, *, tenant_id: UUID, dispatch_id: UUID
) -> DeliveryIntentView:
    """Read the provider-neutral publication fact without exposing stored PII."""

    row = db.scalar(
        select(CampaignDeliveryIntent).where(
            CampaignDeliveryIntent.tenant_id == tenant_id,
            CampaignDeliveryIntent.dispatch_id == dispatch_id,
        )
    )
    if row is None:
        raise DeliveryIntentNotFound(f"dispatch {dispatch_id} was not found")
    return DeliveryIntentView(
        id=row.id,
        campaign_id=row.campaign_id,
        recipient_step_id=row.recipient_step_id,
        dispatch_id=row.dispatch_id,
        channel=row.channel,
        address_hash=row.address_hash,
        sender_key=row.sender_key,
        template_revision=row.template_revision,
        rendered_fingerprint=row.rendered_fingerprint,
        outbox_event_id=row.outbox_event_id,
        published_at=_as_utc(row.published_at),
        scrubbed_at=_as_utc(row.scrubbed_at) if row.scrubbed_at is not None else None,
    )


def record_observation(
    db: Session,
    *,
    tenant_id: UUID,
    observation: Observation,
    timers: TimerPort,
    idempotency_expires_at: datetime,
    recorded_at: datetime,
) -> ObservationResult:
    located = db.scalar(
        select(CampaignDeliveryIntent).where(
            CampaignDeliveryIntent.tenant_id == tenant_id,
            CampaignDeliveryIntent.dispatch_id == observation.dispatch_id,
        )
    )
    if located is None:
        raise DeliveryIntentNotFound(
            f"dispatch {observation.dispatch_id} was not found"
        )
    # Campaign first, then the step: the same order every other writer uses.
    campaign = _campaign(db, tenant_id, located.campaign_id, lock=True)

    def operation(session: Session) -> Mapping[str, object]:
        step = _lock_step(session, tenant_id, located.recipient_step_id)
        if step is None:
            raise DeliveryIntentNotFound("delivery intent lost its recipient step")
        row = CampaignObservation(
            tenant_id=tenant_id,
            campaign_id=located.campaign_id,
            recipient_step_id=step.id,
            delivery_intent_id=located.id,
            dispatch_id=located.dispatch_id,
            kind=observation.kind.value,
            delivery_state=(
                observation.delivery_state.value if observation.delivery_state else None
            ),
            source_owner=observation.source_owner,
            source_event_id=observation.source_event_id,
            source_fingerprint=observation.source_fingerprint,
            correlation_ref=observation.correlation_ref,
            occurred_at=observation.occurred_at,
            created_at=recorded_at,
        )
        session.add(row)
        session.flush()
        before = _contribution(step)
        new_state: str | None = None
        if observation.kind == ObservationKind.DELIVERY:
            if observation.delivery_state is None:
                raise CampaignError("delivery observation lost its typed state")
            candidate = observation.delivery_state.value
            current = step.delivery_state
            if current in _PROTECTED_STATES:
                new_state = current
            elif candidate in _PROTECTED_STATES and step.resolved_at is not None:
                # A late refusal or cancellation never erases a delivered or
                # accepted fact the step already settled on. The observation
                # row still records what the provider said.
                new_state = current
            elif _DELIVERY_PRECEDENCE[candidate] > _DELIVERY_PRECEDENCE[current]:
                new_state = candidate
            else:
                new_state = current
            step.delivery_state = new_state
            if (
                step.status == RecipientStepStatus.DELIVERY_HELD.value
                and _DELIVERY_PRECEDENCE[candidate]
                >= _DELIVERY_PRECEDENCE[DeliveryState.ACCEPTED.value]
            ):
                # The transport took the message, so the hold no longer applies.
                # An earlier state proves nothing left, and resume republishes.
                step.status = RecipientStepStatus.INTENT_PUBLISHED.value
        elif observation.kind == ObservationKind.OPEN:
            step.first_opened_at = step.first_opened_at or observation.occurred_at
            step.open_count += 1
        elif observation.kind == ObservationKind.CLICK:
            step.first_clicked_at = step.first_clicked_at or observation.occurred_at
            step.click_count += 1
            # CRM parity: a click proves an open even when the open pixel never fired.
            step.first_opened_at = step.first_opened_at or observation.occurred_at
            step.open_count = max(step.open_count, 1)
        elif observation.kind == ObservationKind.REPLY:
            step.first_replied_at = step.first_replied_at or observation.occurred_at
            step.reply_count += 1

        if observation.kind in {
            ObservationKind.REPLY,
            ObservationKind.CONVERSION_CORRELATION,
        }:
            recipient_id = step.recipient_id
            response_payload = {
                "contract": "campaigns.response.v1",
                "campaign_id": str(located.campaign_id),
                "recipient_id": str(recipient_id),
                "recipient_step_id": str(step.id),
                "observation_id": str(row.id),
                "kind": observation.kind.value,
                "correlation_ref": observation.correlation_ref,
                "occurred_at": observation.occurred_at.isoformat(),
            }
            event = enqueue_event(
                session,
                tenant_id=tenant_id,
                event_type=RESPONSE_EVENT_TYPE,
                payload=response_payload,
                correlation_id=str(row.id),
            )
            session.add(
                CampaignResponse(
                    tenant_id=tenant_id,
                    campaign_id=located.campaign_id,
                    recipient_id=recipient_id,
                    recipient_step_id=step.id,
                    observation_id=row.id,
                    kind=observation.kind.value,
                    correlation_ref=observation.correlation_ref,
                    fingerprint=fingerprint(response_payload),
                    emitted_outbox_event_id=event.id,
                    occurred_at=observation.occurred_at,
                    created_at=recorded_at,
                )
            )
        step.updated_at = recorded_at
        session.flush()

        settled = False
        if new_state is not None and step.resolved_at is None:
            terminal = new_state in _RESOLVED_DELIVERY
            if terminal or new_state == DeliveryState.ACCEPTED.value:
                definitions = _later_definitions(
                    session, tenant_id, step.step_id, step.position
                )
                if terminal or _accepted_settles(
                    session, tenant_id=tenant_id, step=step, definitions=definitions
                ):
                    settled = _settle_step(
                        session,
                        campaign=campaign,
                        step=step,
                        status=RecipientStepStatus.RESOLVED,
                        delivery_state=DeliveryState(new_state),
                        at=observation.occurred_at,
                        timers=timers,
                        skip_chain=new_state in _PROTECTED_STATES,
                        before=before,
                        definitions=definitions,
                        recorded_at=recorded_at,
                    )
        if not settled:
            delta = _difference(before, _contribution(step))
            if delta:
                _bump_counters(
                    session,
                    tenant_id=tenant_id,
                    campaign_id=located.campaign_id,
                    delta=delta,
                    at=recorded_at,
                )
        return {"observation_id": str(row.id)}

    outcome = execute_once(
        db,
        tenant_id=tenant_id,
        scope="campaigns.observation",
        key=f"{observation.source_owner}:{observation.source_event_id}",
        operation=operation,
        fingerprint=fingerprint_of(observation.fingerprint_payload()),
        correlation_id=str(observation.dispatch_id),
        expires_at=idempotency_expires_at,
    )
    return ObservationResult(
        observation_id=UUID(str(outcome.result["observation_id"])),
        replayed=outcome.replayed,
    )


def pause_campaign(
    db: Session,
    *,
    tenant_id: UUID,
    campaign_id: UUID,
    paused_at: datetime,
) -> Campaign:
    campaign = _campaign(db, tenant_id, campaign_id, lock=True)
    if campaign.status not in {
        CampaignStatus.SCHEDULED.value,
        CampaignStatus.SENDING.value,
    }:
        raise InvalidTransition(f"cannot pause a campaign in {campaign.status!r}")
    campaign.status = CampaignStatus.PAUSED.value
    campaign.paused_at = paused_at
    campaign.updated_at = paused_at
    db.flush()
    return campaign


def resume_campaign(
    db: Session,
    *,
    tenant_id: UUID,
    campaign_id: UUID,
    timers: TimerPort,
    resumed_at: datetime,
) -> Campaign:
    _aware("resumed_at", resumed_at)
    campaign = _campaign(db, tenant_id, campaign_id, lock=True)
    if campaign.status != CampaignStatus.PAUSED.value:
        raise InvalidTransition("only a paused campaign can resume")
    revision = _revision(db, tenant_id, campaign)
    if revision.delivery_expires_at is not None and resumed_at >= _as_utc(
        revision.delivery_expires_at
    ):
        raise InvalidTransition(
            "campaign delivery deadline has passed; cancel the campaign instead"
        )
    campaign.status = (
        CampaignStatus.SENDING.value
        if campaign.started_at is not None
        else CampaignStatus.SCHEDULED.value
    )
    campaign.paused_at = None
    campaign.updated_at = resumed_at
    db.flush()
    for row in db.scalars(
        select(CampaignRecipientStep)
        .where(
            CampaignRecipientStep.tenant_id == tenant_id,
            CampaignRecipientStep.campaign_id == campaign_id,
            CampaignRecipientStep.status.in_(
                [
                    RecipientStepStatus.SCHEDULED.value,
                    RecipientStepStatus.DEFERRED.value,
                ]
            ),
        )
        .order_by(CampaignRecipientStep.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ):
        due_at = max(_as_utc(row.due_at), resumed_at)
        timer = timers.schedule(
            db,
            tenant_id=tenant_id,
            identity=_step_identity(row),
            due_at=due_at,
            output=TimerOutput(DUE_EVENT_TYPE),
            recorded_at=resumed_at,
            expires_at=_as_utc(campaign.evidence_expires_at),
        )
        row.due_at = due_at
        row.timer_generation = timer.generation
        row.status = RecipientStepStatus.SCHEDULED.value
        row.updated_at = resumed_at
    # Held deliveries come back as one new event each, with the same dispatch id.
    held = db.execute(
        select(CampaignRecipientStep, CampaignDeliveryIntent)
        .select_from(CampaignRecipientStep)
        .join(
            CampaignDeliveryIntent,
            and_(
                CampaignDeliveryIntent.tenant_id == CampaignRecipientStep.tenant_id,
                CampaignDeliveryIntent.recipient_step_id == CampaignRecipientStep.id,
            ),
        )
        .where(
            CampaignRecipientStep.tenant_id == tenant_id,
            CampaignRecipientStep.campaign_id == campaign_id,
            CampaignRecipientStep.status == RecipientStepStatus.DELIVERY_HELD.value,
        )
        # Intent id order matches the privacy purge, which locks intents in id
        # order without the campaign lock; any other order can deadlock.
        .order_by(CampaignDeliveryIntent.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all()
    for step, intent in held:
        event = enqueue_event(
            db,
            tenant_id=tenant_id,
            event_type=DELIVERY_EVENT_TYPE,
            payload=_delivery_payload(intent),
            correlation_id=str(intent.dispatch_id),
        )
        intent.outbox_event_id = event.id
        step.status = RecipientStepStatus.INTENT_PUBLISHED.value
        step.updated_at = resumed_at
    db.flush()
    rebuild_counters(
        db, tenant_id=tenant_id, campaign_id=campaign_id, rebuilt_at=resumed_at
    )
    return campaign


def cancel_campaign(
    db: Session,
    *,
    tenant_id: UUID,
    campaign_id: UUID,
    timers: TimerPort,
    reason: str,
    cancelled_at: datetime,
) -> Campaign:
    campaign = _campaign(db, tenant_id, campaign_id, lock=True)
    if campaign.status in {
        CampaignStatus.CANCELLED.value,
        CampaignStatus.COMPLETED.value,
    }:
        if campaign.status == CampaignStatus.CANCELLED.value:
            return campaign
        raise InvalidTransition("a completed campaign cannot be cancelled")
    campaign.status = CampaignStatus.CANCELLED.value
    campaign.cancelled_at = cancelled_at
    campaign.cancellation_reason = reason.strip() or "cancelled"
    campaign.updated_at = cancelled_at
    db.flush()
    for row in db.scalars(
        select(CampaignRecipientStep)
        .where(
            CampaignRecipientStep.tenant_id == tenant_id,
            CampaignRecipientStep.campaign_id == campaign_id,
            CampaignRecipientStep.status.in_(
                [
                    RecipientStepStatus.SCHEDULED.value,
                    RecipientStepStatus.DEFERRED.value,
                    RecipientStepStatus.DELIVERY_HELD.value,
                ]
            ),
        )
        .order_by(CampaignRecipientStep.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ):
        if row.status != RecipientStepStatus.DELIVERY_HELD.value:
            # A held step has no timer: its trigger was already consumed.
            timers.cancel(
                db,
                tenant_id=tenant_id,
                identity=_step_identity(row),
                recorded_at=cancelled_at,
            )
        row.status = RecipientStepStatus.CANCELLED.value
        row.delivery_state = DeliveryState.CANCELLED.value
        row.resolved_at = cancelled_at
        row.updated_at = cancelled_at
    db.flush()
    rebuild_counters(
        db, tenant_id=tenant_id, campaign_id=campaign_id, rebuilt_at=cancelled_at
    )
    return campaign


def _reconcile_locked(
    db: Session, *, campaign: Campaign, reconciled_at: datetime
) -> Campaign:
    """Complete the campaign when every recipient reached a terminal row.

    Set-based: a constant number of aggregate queries however many recipients.
    """

    if campaign.status in {
        CampaignStatus.CANCELLED.value,
        CampaignStatus.COMPLETED.value,
        CampaignStatus.DRAFT.value,
    }:
        return campaign
    tenant_id, campaign_id = campaign.tenant_id, campaign.id
    unresolved = db.scalar(
        select(func.count())
        .select_from(CampaignRecipientStep)
        .where(
            CampaignRecipientStep.tenant_id == tenant_id,
            CampaignRecipientStep.campaign_id == campaign_id,
            CampaignRecipientStep.resolved_at.is_(None),
        )
    )
    if int(unresolved or 0) != 0:
        return campaign
    revision = _revision(db, tenant_id, campaign)
    last_position = db.scalar(
        select(func.max(CampaignStep.position)).where(
            CampaignStep.tenant_id == tenant_id,
            CampaignStep.revision_id == revision.id,
        )
    )
    recipients = int(
        db.scalar(
            select(func.count())
            .select_from(CampaignRecipient)
            .where(
                CampaignRecipient.tenant_id == tenant_id,
                CampaignRecipient.campaign_id == campaign_id,
            )
        )
        or 0
    )
    terminal_rows = int(
        db.scalar(
            select(func.count())
            .select_from(CampaignRecipientStep)
            .where(
                CampaignRecipientStep.tenant_id == tenant_id,
                CampaignRecipientStep.campaign_id == campaign_id,
                CampaignRecipientStep.position == int(last_position or 0),
                CampaignRecipientStep.resolved_at.is_not(None),
            )
        )
        or 0
    )
    suppressed_without_step = len(_audience_suppressed_ids(db, tenant_id, campaign_id))
    if terminal_rows + suppressed_without_step >= recipients:
        campaign.status = CampaignStatus.COMPLETED.value
        campaign.completed_at = reconciled_at
        campaign.updated_at = reconciled_at
        db.flush()
    return campaign


def reconcile_campaign(
    db: Session,
    *,
    tenant_id: UUID,
    campaign_id: UUID,
    reconciled_at: datetime,
) -> Campaign:
    campaign = _campaign(db, tenant_id, campaign_id, lock=True)
    return _reconcile_locked(db, campaign=campaign, reconciled_at=reconciled_at)


def complete_campaign(
    db: Session,
    *,
    tenant_id: UUID,
    campaign_id: UUID,
    completed_at: datetime,
) -> Campaign:
    campaign = reconcile_campaign(
        db,
        tenant_id=tenant_id,
        campaign_id=campaign_id,
        reconciled_at=completed_at,
    )
    if campaign.status != CampaignStatus.COMPLETED.value:
        raise InvalidTransition("campaign still has unresolved recipient progression")
    return campaign


def repair_progression(
    db: Session,
    *,
    tenant_id: UUID,
    campaign_id: UUID,
    timers: TimerPort,
    repaired_at: datetime,
    limit: int,
) -> RepairResult:
    """Heal progression a2 left behind; bounded and idempotent.

    In position order it settles accepted steps that the accepted rule would
    settle and writes missing successors for settled steps, then rebuilds the
    counters and reconciles completion. A second run finds nothing to do.
    """

    _aware("repaired_at", repaired_at)
    if limit < 1:
        raise CampaignError("repair limit must be positive")
    campaign = _campaign(db, tenant_id, campaign_id, lock=True)
    settled = 0
    written = 0
    if campaign.status in {
        CampaignStatus.CANCELLED.value,
        CampaignStatus.DRAFT.value,
    }:
        return RepairResult(settled=0, successors_written=0)
    # Which positions an accepted receipt settles is known from the revision's
    # step rules, so eligibility is decided in SQL before the limit; otherwise
    # rows that can never settle would fill every page. A recipient stop makes
    # any position eligible. Stored `advance_on` values are never rewritten.
    revision = _revision(db, tenant_id, campaign)
    rules = list(
        db.scalars(
            select(CampaignStep)
            .where(
                CampaignStep.tenant_id == tenant_id,
                CampaignStep.revision_id == revision.id,
            )
            .order_by(CampaignStep.position)
        )
    )
    by_position = {rule.position: rule for rule in rules}
    settling_positions = [
        rule.position
        for rule in rules
        if (successor := by_position.get(rule.position + 1)) is None
        or DeliveryState.ACCEPTED.value in successor.advance_on
    ]
    stopped = exists().where(
        CampaignRecipientStop.tenant_id == CampaignRecipientStep.tenant_id,
        CampaignRecipientStop.recipient_id == CampaignRecipientStep.recipient_id,
    )
    waiting = list(
        db.scalars(
            select(CampaignRecipientStep)
            .where(
                CampaignRecipientStep.tenant_id == tenant_id,
                CampaignRecipientStep.campaign_id == campaign_id,
                CampaignRecipientStep.resolved_at.is_(None),
                CampaignRecipientStep.delivery_state == DeliveryState.ACCEPTED.value,
                or_(
                    CampaignRecipientStep.position.in_(settling_positions),
                    stopped,
                ),
            )
            .order_by(CampaignRecipientStep.position, CampaignRecipientStep.id)
            .limit(limit)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    )
    for step in waiting:
        definitions = _later_definitions(db, tenant_id, step.step_id, step.position)
        if _accepted_settles(
            db, tenant_id=tenant_id, step=step, definitions=definitions
        ) and _settle_step(
            db,
            campaign=campaign,
            step=step,
            status=RecipientStepStatus.RESOLVED,
            delivery_state=DeliveryState.ACCEPTED,
            at=repaired_at,
            timers=timers,
            definitions=definitions,
        ):
            settled += 1
    current = aliased(CampaignStep)
    following = aliased(CampaignStep)
    later = aliased(CampaignRecipientStep)
    stuck = list(
        db.scalars(
            select(CampaignRecipientStep)
            .join(
                current,
                and_(
                    current.tenant_id == CampaignRecipientStep.tenant_id,
                    current.id == CampaignRecipientStep.step_id,
                ),
            )
            .join(
                following,
                and_(
                    following.tenant_id == current.tenant_id,
                    following.revision_id == current.revision_id,
                    following.position == CampaignRecipientStep.position + 1,
                ),
            )
            .where(
                CampaignRecipientStep.tenant_id == tenant_id,
                CampaignRecipientStep.campaign_id == campaign_id,
                CampaignRecipientStep.resolved_at.is_not(None),
                ~exists().where(
                    later.tenant_id == CampaignRecipientStep.tenant_id,
                    later.recipient_id == CampaignRecipientStep.recipient_id,
                    later.position == CampaignRecipientStep.position + 1,
                ),
            )
            .order_by(CampaignRecipientStep.position, CampaignRecipientStep.id)
            .limit(limit)
            .with_for_update(of=CampaignRecipientStep)
            .execution_options(populate_existing=True)
        )
    )
    for step in stuck:
        _materialize_chain(
            db,
            campaign=campaign,
            current=step,
            timers=timers,
            at=repaired_at,
            skip=step.delivery_state in _PROTECTED_STATES,
        )
        written += 1
    db.flush()
    rebuild_counters(
        db, tenant_id=tenant_id, campaign_id=campaign_id, rebuilt_at=repaired_at
    )
    _reconcile_locked(db, campaign=campaign, reconciled_at=repaired_at)
    return RepairResult(settled=settled, successors_written=written)


def request_unsubscribe(
    db: Session,
    *,
    tenant_id: UUID,
    command: UnsubscribeRequest,
    idempotency_expires_at: datetime,
) -> UnsubscribeResult:
    request_fp = fingerprint(
        {
            **command.fingerprint_payload(),
            "address": None,
            "address_hash": _address_hash(command.channel, command.address),
        }
    )

    def operation(session: Session) -> Mapping[str, object]:
        suppress(
            session,
            tenant_id,
            channel=command.channel,
            address=command.address,
            reason="unsubscribe",
        )
        row = CampaignUnsubscribeRequest(
            tenant_id=tenant_id,
            campaign_id=command.campaign_id,
            recipient_id=command.recipient_id,
            channel=command.channel,
            destination_hash=_address_hash(command.channel, command.address),
            source_owner=command.source_owner,
            source_event_id=command.source_event_id,
            source_fingerprint=command.source_fingerprint,
            reason="unsubscribe",
            requested_at=command.requested_at,
            created_at=command.requested_at,
        )
        session.add(row)
        session.flush()
        return {"request_id": str(row.id)}

    outcome = execute_once(
        db,
        tenant_id=tenant_id,
        scope="campaigns.unsubscribe",
        key=f"{command.source_owner}:{command.source_event_id}",
        operation=operation,
        fingerprint=request_fp,
        expires_at=idempotency_expires_at,
    )
    row = db.get(CampaignUnsubscribeRequest, UUID(str(outcome.result["request_id"])))
    if row is None or row.tenant_id != tenant_id:
        raise CampaignError("unsubscribe replay evidence is missing")
    return UnsubscribeResult(request_id=row.id, replayed=outcome.replayed)


def response_facts(
    db: Session, *, tenant_id: UUID, campaign_id: UUID
) -> tuple[ResponseFact, ...]:
    """Return facts an assembly may submit to Sales without making its decision."""

    _campaign(db, tenant_id, campaign_id)
    rows = db.scalars(
        select(CampaignResponse)
        .where(
            CampaignResponse.tenant_id == tenant_id,
            CampaignResponse.campaign_id == campaign_id,
        )
        .order_by(CampaignResponse.occurred_at, CampaignResponse.id)
    )
    return tuple(
        ResponseFact(
            id=row.id,
            campaign_id=row.campaign_id,
            recipient_id=row.recipient_id,
            recipient_step_id=row.recipient_step_id,
            observation_id=row.observation_id,
            kind=ObservationKind(row.kind),
            correlation_ref=row.correlation_ref,
            fingerprint_sha256=row.fingerprint,
            occurred_at=_as_utc(row.occurred_at),
        )
        for row in rows
    )


def _expected_counters(
    db: Session, tenant_id: UUID, campaign_id: UUID
) -> dict[str, int]:
    """Counter authority: a fixed number of aggregate queries, no per-row work."""

    def count_where(*conditions: ColumnElement[bool]) -> ColumnElement[int]:
        return func.coalesce(
            func.sum(case((and_(*conditions), 1), else_=0)),
            0,
        )

    total_recipients = int(
        db.scalar(
            select(func.count())
            .select_from(CampaignRecipient)
            .where(
                CampaignRecipient.tenant_id == tenant_id,
                CampaignRecipient.campaign_id == campaign_id,
            )
        )
        or 0
    )
    steps = CampaignRecipientStep
    aggregate = db.execute(
        select(
            count_where(steps.resolved_at.is_(None)),
            count_where(steps.delivery_state == DeliveryState.ACCEPTED.value),
            count_where(steps.delivery_state.in_(sorted(_DELIVERED_STATES))),
            count_where(steps.delivery_state.in_(sorted(_FAILED_STATES))),
            count_where(steps.first_opened_at.is_not(None)),
            count_where(steps.first_clicked_at.is_not(None)),
            count_where(steps.first_replied_at.is_not(None)),
        ).where(steps.tenant_id == tenant_id, steps.campaign_id == campaign_id)
    ).one()
    # One recipient counts once whether refused at audience time or at a step.
    refused_at_step = select(steps.recipient_id.label("recipient_id")).where(
        steps.tenant_id == tenant_id,
        steps.campaign_id == campaign_id,
        steps.delivery_state == DeliveryState.SUPPRESSED.value,
    )
    refused_at_audience = select(
        CampaignConsentReceipt.recipient_id.label("recipient_id")
    ).where(
        CampaignConsentReceipt.tenant_id == tenant_id,
        CampaignConsentReceipt.campaign_id == campaign_id,
        CampaignConsentReceipt.phase == "audience",
        CampaignConsentReceipt.allowed.is_(False),
    )
    suppressed = int(
        db.scalar(
            select(func.count()).select_from(
                union(refused_at_step, refused_at_audience).subquery()
            )
        )
        or 0
    )
    intents = int(
        db.scalar(
            select(func.count())
            .select_from(CampaignDeliveryIntent)
            .where(
                CampaignDeliveryIntent.tenant_id == tenant_id,
                CampaignDeliveryIntent.campaign_id == campaign_id,
            )
        )
        or 0
    )
    pending, accepted, delivered, failed, opened, clicked, replied = (
        int(value or 0) for value in aggregate
    )
    return {
        "total_recipients": total_recipients,
        "pending": pending,
        "suppressed": suppressed,
        "intents_published": intents,
        "accepted": accepted,
        "delivered": delivered,
        "failed": failed,
        "opened": opened,
        "clicked": clicked,
        "replied": replied,
    }


def rebuild_counters(
    db: Session,
    *,
    tenant_id: UUID,
    campaign_id: UUID,
    rebuilt_at: datetime,
) -> CampaignCounter:
    # Deltas are the normal write path, so an overwrite computed without the
    # campaign lock could erase a concurrent settle. Take the lock first, in
    # the documented order (campaign before counter).
    _campaign(db, tenant_id, campaign_id, lock=True)
    expected = _expected_counters(db, tenant_id, campaign_id)
    counter = db.scalar(
        select(CampaignCounter)
        .where(
            CampaignCounter.tenant_id == tenant_id,
            CampaignCounter.campaign_id == campaign_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if counter is None:
        counter = CampaignCounter(tenant_id=tenant_id, campaign_id=campaign_id)
        db.add(counter)
    for name, value in expected.items():
        setattr(counter, name, value)
    counter.rebuilt_at = rebuilt_at
    counter.updated_at = rebuilt_at
    db.flush()
    return counter


def _missing_publication_ids(
    db: Session, tenant_id: UUID, campaign_id: UUID
) -> tuple[UUID, ...]:
    """Unresolved intents whose event is missing or still the v1 shape.

    A step the transport already accepted, and a held step, are excluded: the
    first needs no event, the second is published again on resume.
    """

    return tuple(
        db.scalars(
            select(CampaignDeliveryIntent.id)
            .join(
                CampaignRecipientStep,
                and_(
                    CampaignRecipientStep.tenant_id == CampaignDeliveryIntent.tenant_id,
                    CampaignRecipientStep.id
                    == CampaignDeliveryIntent.recipient_step_id,
                ),
            )
            .outerjoin(
                OutboxEvent,
                and_(
                    OutboxEvent.tenant_id == CampaignDeliveryIntent.tenant_id,
                    OutboxEvent.id == CampaignDeliveryIntent.outbox_event_id,
                ),
            )
            .where(
                CampaignDeliveryIntent.tenant_id == tenant_id,
                CampaignDeliveryIntent.campaign_id == campaign_id,
                CampaignRecipientStep.resolved_at.is_(None),
                CampaignRecipientStep.delivery_state != DeliveryState.ACCEPTED.value,
                CampaignRecipientStep.status != RecipientStepStatus.DELIVERY_HELD.value,
                or_(
                    OutboxEvent.id.is_(None),
                    OutboxEvent.event_type != DELIVERY_EVENT_TYPE,
                ),
            )
            .order_by(CampaignDeliveryIntent.id)
        )
    )


def report_drift(db: Session, *, tenant_id: UUID, campaign_id: UUID) -> DriftReport:
    _campaign(db, tenant_id, campaign_id)
    expected = _expected_counters(db, tenant_id, campaign_id)
    counter = db.scalar(
        select(CampaignCounter).where(
            CampaignCounter.tenant_id == tenant_id,
            CampaignCounter.campaign_id == campaign_id,
        )
    )
    fields: dict[str, tuple[int, int]] = {}
    for name, value in expected.items():
        actual = int(getattr(counter, name)) if counter is not None else 0
        if actual != value:
            fields[name] = (actual, value)
    return DriftReport(
        fields=fields,
        missing_publications=_missing_publication_ids(db, tenant_id, campaign_id),
    )


def repair_missing_publications(
    db: Session,
    *,
    tenant_id: UUID,
    campaign_id: UUID,
    repaired_at: datetime,
) -> int:
    """Publish the v2 pointer again, with the same dispatch id, where it is missing.

    Intents still carrying a v1 event are included: the v1 payload held the
    address and content, and this module never edits another module's outbox.
    """

    _campaign(db, tenant_id, campaign_id, lock=True)
    repaired = 0
    for intent_id in _missing_publication_ids(db, tenant_id, campaign_id):
        located = db.scalar(
            select(CampaignDeliveryIntent).where(
                CampaignDeliveryIntent.tenant_id == tenant_id,
                CampaignDeliveryIntent.id == intent_id,
            )
        )
        if located is None:
            continue
        step = _lock_step(db, tenant_id, located.recipient_step_id)
        intent = _lock_intent(db, tenant_id, intent_id)
        if (
            step is None
            or intent is None
            or step.resolved_at is not None
            or step.delivery_state == DeliveryState.ACCEPTED.value
            or step.status == RecipientStepStatus.DELIVERY_HELD.value
        ):
            continue
        event = enqueue_event(
            db,
            tenant_id=tenant_id,
            event_type=DELIVERY_EVENT_TYPE,
            payload=_delivery_payload(intent),
            correlation_id=str(intent.dispatch_id),
        )
        intent.outbox_event_id = event.id
        repaired += 1
    db.flush()
    return repaired


def purge_expired_pii(
    db: Session,
    *,
    tenant_id: UUID,
    before: datetime,
    limit: int,
    scrubbed_at: datetime,
) -> int:
    """Scrub expired personal data without taking the campaign lock.

    Rows are locked ``FOR NO KEY UPDATE`` in id order, recipients then intents,
    so a delivery gate holding an intent and inserting a receipt (a key-share
    lock on the recipient) cannot deadlock with it.
    """

    if limit < 1:
        raise CampaignError("privacy purge limit must be positive")
    recipients = list(
        db.scalars(
            select(CampaignRecipient)
            .where(
                CampaignRecipient.tenant_id == tenant_id,
                CampaignRecipient.pii_expires_at <= before,
                CampaignRecipient.scrubbed_at.is_(None),
            )
            .order_by(CampaignRecipient.id)
            .limit(limit)
            .with_for_update(key_share=True)
        )
    )
    for recipient in recipients:
        recipient.address = None
        recipient.context = {}
        recipient.scrubbed_at = scrubbed_at
    remaining = max(0, limit - len(recipients))
    intents: list[CampaignDeliveryIntent] = []
    if remaining:
        intents = list(
            db.scalars(
                select(CampaignDeliveryIntent)
                .where(
                    CampaignDeliveryIntent.tenant_id == tenant_id,
                    CampaignDeliveryIntent.pii_expires_at <= before,
                    CampaignDeliveryIntent.scrubbed_at.is_(None),
                )
                .order_by(CampaignDeliveryIntent.id)
                .limit(remaining)
                .with_for_update(key_share=True)
            )
        )
        for intent in intents:
            intent.address = None
            intent.sender_address = None
            intent.sender_display_name = None
            intent.rendered_subject = None
            intent.rendered_body = None
            intent.rendered_html = None
            intent.scrubbed_at = scrubbed_at
    db.flush()
    return len(recipients) + len(intents)


_COUNTER_NAMES: Final[tuple[str, ...]] = (
    "total_recipients",
    "pending",
    "suppressed",
    "intents_published",
    "accepted",
    "delivered",
    "failed",
    "opened",
    "clicked",
    "replied",
)


def _counter_or_computed(
    db: Session, tenant_id: UUID, campaign_id: UUID
) -> CounterView:
    """The stored counters, or computed ones when missing; a read never writes."""

    counter = db.scalar(
        select(CampaignCounter).where(
            CampaignCounter.tenant_id == tenant_id,
            CampaignCounter.campaign_id == campaign_id,
        )
    )
    if counter is None:
        values = _expected_counters(db, tenant_id, campaign_id)
    else:
        values = {name: int(getattr(counter, name)) for name in _COUNTER_NAMES}
    return CounterView(**{name: values[name] for name in _COUNTER_NAMES})


def _recipient_views(
    db: Session, tenant_id: UUID, recipients: list[CampaignRecipient]
) -> tuple[RecipientView, ...]:
    """Hash-only views for a set of recipients in two queries, never per row."""

    if not recipients:
        return ()
    ids = [recipient.id for recipient in recipients]
    receipts: dict[UUID, list[ConsentReceiptView]] = {}
    for receipt in db.scalars(
        select(CampaignConsentReceipt)
        .where(
            CampaignConsentReceipt.tenant_id == tenant_id,
            CampaignConsentReceipt.recipient_id.in_(ids),
        )
        .order_by(CampaignConsentReceipt.evaluated_at, CampaignConsentReceipt.id)
    ):
        receipts.setdefault(receipt.recipient_id, []).append(
            ConsentReceiptView(
                phase=receipt.phase,
                allowed=receipt.allowed,
                reason=receipt.reason,
                evaluated_at=receipt.evaluated_at,
                policy_owner=receipt.policy_owner,
            )
        )
    steps: dict[UUID, list[RecipientStepView]] = {}
    for step in db.scalars(
        select(CampaignRecipientStep)
        .where(
            CampaignRecipientStep.tenant_id == tenant_id,
            CampaignRecipientStep.recipient_id.in_(ids),
        )
        .order_by(CampaignRecipientStep.position)
    ):
        steps.setdefault(step.recipient_id, []).append(
            RecipientStepView(
                id=step.id,
                position=step.position,
                status=RecipientStepStatus(step.status),
                delivery_state=DeliveryState(step.delivery_state),
                due_at=step.due_at,
                first_opened_at=step.first_opened_at,
                first_clicked_at=step.first_clicked_at,
                first_replied_at=step.first_replied_at,
            )
        )
    return tuple(
        RecipientView(
            id=recipient.id,
            source_owner=recipient.source_owner,
            source_subject_id=recipient.source_subject_id,
            address_hash=recipient.address_hash,
            consent_receipts=tuple(receipts.get(recipient.id, ())),
            steps=tuple(steps.get(recipient.id, ())),
        )
        for recipient in recipients
    )


def campaign_snapshot(
    db: Session, *, tenant_id: UUID, campaign_id: UUID
) -> CampaignSnapshot:
    """Whole-campaign read in a constant number of queries.

    Use ``campaign_overview`` and ``list_campaign_recipients`` for large
    campaigns; this call loads every recipient.
    """

    campaign = _campaign(db, tenant_id, campaign_id)
    revision = _revision(db, tenant_id, campaign)
    counters = _counter_or_computed(db, tenant_id, campaign_id)
    recipients = list(
        db.scalars(
            select(CampaignRecipient)
            .where(
                CampaignRecipient.tenant_id == tenant_id,
                CampaignRecipient.campaign_id == campaign_id,
            )
            .order_by(CampaignRecipient.created_at, CampaignRecipient.id)
        )
    )
    return CampaignSnapshot(
        id=campaign.id,
        code=campaign.code,
        name=campaign.name,
        status=CampaignStatus(campaign.status),
        revision_number=revision.revision_number,
        counters=counters,
        recipients=_recipient_views(db, tenant_id, recipients),
        scheduled_at=_as_utc(campaign.scheduled_at),
        timezone=revision.timezone,
        delivery_expires_at=_as_utc(revision.delivery_expires_at)
        if revision.delivery_expires_at is not None
        else None,
    )


def recipient_timeline(
    db: Session,
    *,
    tenant_id: UUID,
    recipient_id: UUID,
    campaign_id: UUID | None = None,
) -> RecipientView:
    statement = select(CampaignRecipient).where(
        CampaignRecipient.tenant_id == tenant_id,
        CampaignRecipient.id == recipient_id,
    )
    if campaign_id is not None:
        statement = statement.where(CampaignRecipient.campaign_id == campaign_id)
    recipient = db.scalar(statement)
    if recipient is None:
        raise CampaignNotFound(f"campaign recipient {recipient_id} was not found")
    return _recipient_views(db, tenant_id, [recipient])[0]


def _page_limit(limit: int) -> int:
    if not 1 <= limit <= 200:
        raise CampaignError("page limit must be between 1 and 200")
    return limit


def list_campaigns(
    db: Session,
    *,
    tenant_id: UUID,
    statuses: Collection[CampaignStatus] | None = None,
    after: PageCursor | None = None,
    limit: int = 50,
) -> CampaignPage:
    size = _page_limit(limit)
    statement = select(Campaign).where(Campaign.tenant_id == tenant_id)
    if statuses is not None:
        statement = statement.where(
            Campaign.status.in_(sorted(status.value for status in statuses))
        )
    if after is not None:
        statement = statement.where(
            or_(
                Campaign.created_at > after.created_at,
                and_(Campaign.created_at == after.created_at, Campaign.id > after.id),
            )
        )
    rows = list(
        db.scalars(statement.order_by(Campaign.created_at, Campaign.id).limit(size + 1))
    )
    page = rows[:size]
    return CampaignPage(
        items=tuple(
            CampaignListItem(
                id=row.id,
                code=row.code,
                name=row.name,
                status=CampaignStatus(row.status),
                scheduled_at=_as_utc(row.scheduled_at),
                created_at=_as_utc(row.created_at),
            )
            for row in page
        ),
        next_after=(
            PageCursor(created_at=_as_utc(page[-1].created_at), id=page[-1].id)
            if len(rows) > size
            else None
        ),
    )


def campaign_overview(
    db: Session, *, tenant_id: UUID, campaign_id: UUID
) -> CampaignOverview:
    """Counters and delivery-state counts without any recipient rows."""

    campaign = _campaign(db, tenant_id, campaign_id)
    revision = _revision(db, tenant_id, campaign)
    counters = _counter_or_computed(db, tenant_id, campaign_id)
    states = {
        str(state): int(count)
        for state, count in db.execute(
            select(CampaignRecipientStep.delivery_state, func.count())
            .where(
                CampaignRecipientStep.tenant_id == tenant_id,
                CampaignRecipientStep.campaign_id == campaign_id,
            )
            .group_by(CampaignRecipientStep.delivery_state)
        )
    }
    return CampaignOverview(
        id=campaign.id,
        code=campaign.code,
        name=campaign.name,
        status=CampaignStatus(campaign.status),
        revision_number=revision.revision_number,
        counters=counters,
        delivery_state_counts=states,
        scheduled_at=_as_utc(campaign.scheduled_at),
        timezone=revision.timezone,
        delivery_expires_at=_as_utc(revision.delivery_expires_at)
        if revision.delivery_expires_at is not None
        else None,
    )


def list_campaign_recipients(
    db: Session,
    *,
    tenant_id: UUID,
    campaign_id: UUID,
    after: PageCursor | None = None,
    limit: int = 50,
) -> RecipientPage:
    size = _page_limit(limit)
    _campaign(db, tenant_id, campaign_id)
    statement = select(CampaignRecipient).where(
        CampaignRecipient.tenant_id == tenant_id,
        CampaignRecipient.campaign_id == campaign_id,
    )
    if after is not None:
        statement = statement.where(
            or_(
                CampaignRecipient.created_at > after.created_at,
                and_(
                    CampaignRecipient.created_at == after.created_at,
                    CampaignRecipient.id > after.id,
                ),
            )
        )
    rows = list(
        db.scalars(
            statement.order_by(
                CampaignRecipient.created_at, CampaignRecipient.id
            ).limit(size + 1)
        )
    )
    page = rows[:size]
    return RecipientPage(
        items=_recipient_views(db, tenant_id, page),
        next_after=(
            PageCursor(created_at=_as_utc(page[-1].created_at), id=page[-1].id)
            if len(rows) > size
            else None
        ),
    )


__all__ = [
    "CAMPAIGN_CATEGORY",
    "CampaignError",
    "CampaignNotFound",
    "DeliveryIntentNotFound",
    "InvalidTransition",
    "RepairNotPossible",
    "SequenceBlocked",
    "SnapshotImmutable",
    "accept_due_work",
    "authorize_delivery",
    "campaign_overview",
    "campaign_snapshot",
    "cancel_campaign",
    "complete_campaign",
    "create_campaign",
    "ingest_audience",
    "list_campaign_recipients",
    "list_campaigns",
    "next_send_at",
    "pause_campaign",
    "purge_expired_pii",
    "rebuild_counters",
    "reconcile_campaign",
    "recipient_timeline",
    "record_observation",
    "repair_missing_publications",
    "repair_progression",
    "report_drift",
    "request_unsubscribe",
    "resume_campaign",
    "revise_campaign",
    "schedule_campaign",
    "stop_recipient",
]
