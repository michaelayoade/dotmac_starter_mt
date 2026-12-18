"""Campaign lifecycle canaries, written before the shared implementation.

These are the Sub parity properties that define the extraction: immutable
audiences, repeated consent checks, ordered nurture progression, deterministic
send windows/senders, one delivery intent, monotonic observations and repairable
projections. Product ORM and provider behavior deliberately do not appear here.
"""

from __future__ import annotations

import hashlib
import inspect
import json
import uuid
import warnings
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta

import pytest
from dotmac_campaigns import (
    AudienceBatch,
    AudienceCandidate,
    CampaignError,
    CampaignKind,
    CampaignNotFound,
    CampaignStatus,
    ContractError,
    CreateCampaign,
    DatedCampaignOccurrence,
    DeliveryDecision,
    DeliveryState,
    DueWorkResult,
    Observation,
    ObservationKind,
    PageCursor,
    RecipientStepStatus,
    RecipientStopReason,
    RenderedMessage,
    RenderRequest,
    SequenceStep,
    SnapshotImmutable,
    StopRecipient,
    UnsubscribeRequest,
    accept_due_work,
    authorize_delivery,
    campaign_overview,
    campaign_snapshot,
    cancel_campaign,
    create_campaign,
    delivery_intent,
    ingest_audience,
    list_campaign_recipients,
    list_campaigns,
    next_send_at,
    pause_campaign,
    purge_expired_pii,
    rebuild_counters,
    recipient_timeline,
    record_observation,
    repair_missing_publications,
    repair_progression,
    report_drift,
    request_unsubscribe,
    response_facts,
    resume_campaign,
    schedule_campaign,
    stop_recipient,
)
from dotmac_campaigns import service as campaigns_service
from dotmac_campaigns.fakes import FakeRenderer, FakeSenderResolver, FakeTimerPort
from dotmac_campaigns.models import (
    ALL_MODELS,
    Campaign,
    CampaignConsentReceipt,
    CampaignCounter,
    CampaignDeliveryIntent,
    CampaignRecipient,
    CampaignRecipientStep,
    CampaignResponse,
    CampaignStep,
)
from dotmac_kernel import consent as kernel_consent
from dotmac_kernel.consent import may_send, register_marketing_categories, suppress
from dotmac_kernel.consent_models import CommunicationSuppression
from dotmac_kernel.idempotency_models import IdempotencyRecord
from dotmac_kernel.messaging.models import OutboxEvent
from dotmac_kernel.models import Base, Tenant
from sqlalchemy import create_engine, event, func, select
from sqlalchemy.orm import Session

TENANT_ID = uuid.uuid4()
NOW = datetime(2026, 8, 18, 8, 0, tzinfo=UTC)


@pytest.fixture
def db() -> Iterator[Session]:
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={
            "schema_translate_map": {"public": None, "mod_campaigns": None}
        },
    )
    tables = (
        Tenant.__table__,
        CommunicationSuppression.__table__,
        IdempotencyRecord.__table__,
        OutboxEvent.__table__,
        *(model.__table__ for model in ALL_MODELS),
    )
    Base.metadata.create_all(engine, tables=tables)
    with Session(engine) as session:
        session.add(Tenant(id=TENANT_ID, slug="campaigns", name="Campaigns"))
        session.flush()
        register_marketing_categories("campaign")
        yield session
    engine.dispose()


def _command(*, scheduled_at: datetime = NOW) -> CreateCampaign:
    return CreateCampaign(
        code="welcome-2026",
        name="Welcome",
        kind=CampaignKind.NURTURE,
        channel="email",
        timezone="Africa/Lagos",
        scheduled_at=scheduled_at,
        send_window_start=time(8, 0),
        send_window_end=time(18, 0),
        sender_key="growth",
        steps=(
            SequenceStep(
                position=0,
                delay=timedelta(0),
                template_slug="welcome-one",
                template_channel="email",
            ),
            SequenceStep(
                position=1,
                delay=timedelta(days=2),
                template_slug="welcome-two",
                template_channel="email",
                advance_on=frozenset({DeliveryState.DELIVERED}),
            ),
        ),
        evidence_expires_at=NOW + timedelta(days=365),
        pii_expires_at=NOW + timedelta(days=90),
    )


def _create(db: Session, *, key: str = "create-1"):
    return create_campaign(
        db,
        tenant_id=TENANT_ID,
        command=_command(),
        idempotency_key=key,
        idempotency_expires_at=NOW + timedelta(days=7),
        recorded_at=NOW,
    )


def _audience(address: str = "person@example.com") -> AudienceBatch:
    return AudienceBatch(
        source_owner="dotmac_sub.subscriber_marketing",
        source_version="cohort-v4",
        source_fingerprint="a" * 64,
        eligibility_reason="new_customer",
        candidates=(
            AudienceCandidate(
                source_subject_id="subscriber-42",
                channel="email",
                address=address,
                context={"first_name": "Ada"},
                eligibility_reason="new_customer",
            ),
        ),
    )


def _publish_first_intent(db: Session, *, timers: FakeTimerPort | None = None):
    campaign = _create(db)
    ingest_audience(
        db,
        tenant_id=TENANT_ID,
        campaign_id=campaign.id,
        batch=_audience(),
        idempotency_key="audience-1",
        idempotency_expires_at=NOW + timedelta(days=7),
        evaluated_at=NOW,
    )
    timer_port = timers or FakeTimerPort()
    schedule_campaign(
        db,
        tenant_id=TENANT_ID,
        campaign_id=campaign.id,
        timers=timer_port,
        idempotency_key="schedule-1",
        idempotency_expires_at=NOW + timedelta(days=7),
        recorded_at=NOW,
    )
    accepted = accept_due_work(
        db,
        tenant_id=TENANT_ID,
        trigger=timer_port.only_current_trigger(),
        timers=timer_port,
        renderer=FakeRenderer(),
        senders=FakeSenderResolver(),
        idempotency_key="due-1",
        idempotency_expires_at=NOW + timedelta(days=7),
        accepted_at=NOW,
    )
    return campaign, timer_port, accepted


def _dated(
    db: Session, *, window: tuple[time, time] | None = None
) -> tuple[Campaign, FakeTimerPort, CreateCampaign]:
    occurrence = DatedCampaignOccurrence(
        local_date=NOW.date(), local_time=time(9), timezone="Africa/Lagos"
    )
    command = occurrence.as_campaign(
        code="holiday",
        name="Holiday greeting",
        channel="email",
        template_slug="holiday",
        sender_key="growth",
        evidence_expires_at=NOW + timedelta(days=365),
        pii_expires_at=NOW + timedelta(days=30),
    )
    if window is not None:
        command = replace(
            command, send_window_start=window[0], send_window_end=window[1]
        )
    campaign = create_campaign(
        db,
        tenant_id=TENANT_ID,
        command=command,
        idempotency_key="holiday-create",
        idempotency_expires_at=NOW + timedelta(days=7),
        recorded_at=NOW,
    )
    ingest_audience(
        db,
        tenant_id=TENANT_ID,
        campaign_id=campaign.id,
        batch=_audience(),
        idempotency_key="holiday-audience",
        idempotency_expires_at=NOW + timedelta(days=7),
        evaluated_at=NOW,
    )
    timers = FakeTimerPort()
    schedule_campaign(
        db,
        tenant_id=TENANT_ID,
        campaign_id=campaign.id,
        timers=timers,
        idempotency_key="holiday-schedule",
        idempotency_expires_at=NOW + timedelta(days=7),
        recorded_at=NOW,
    )
    return campaign, timers, command


def test_dated_occurrence_uses_local_midnight_not_a_fixed_utc_day() -> None:
    occurrence = DatedCampaignOccurrence(
        local_date=NOW.date(), local_time=time(9), timezone="Africa/Lagos"
    )
    assert occurrence.scheduled_at == NOW
    assert occurrence.delivery_expires_at == NOW.replace(hour=23)
    assert (
        occurrence.as_campaign(
            code="greeting",
            name="Greeting",
            channel="sms",
            template_slug="greeting",
            sender_key="support",
            evidence_expires_at=NOW + timedelta(days=30),
            pii_expires_at=NOW + timedelta(days=7),
        ).kind
        is CampaignKind.ONE_TIME
    )


@pytest.mark.parametrize(
    ("day", "clock"),
    (
        (datetime(2026, 3, 8).date(), time(2, 30)),
        (datetime(2026, 11, 1).date(), time(1, 30)),
    ),
)
def test_dated_occurrence_refuses_nonexistent_or_ambiguous_local_time(
    day: date, clock: time
) -> None:
    with pytest.raises(ContractError):
        DatedCampaignOccurrence(
            local_date=day, local_time=clock, timezone="America/New_York"
        )


def test_dated_occurrence_checks_zone_and_naive_wall_clock() -> None:
    for zone, clock in (("invalid/timezone", time(9)), ("UTC", time(9, tzinfo=UTC))):
        with pytest.raises(ContractError):
            DatedCampaignOccurrence(
                local_date=NOW.date(), local_time=clock, timezone=zone
            )


def test_delivery_deadline_must_follow_schedule_and_fit_retention() -> None:
    command = _command()
    for deadline in (NOW, NOW.replace(tzinfo=None), NOW + timedelta(days=91)):
        with pytest.raises(ContractError):
            replace(command, delivery_expires_at=deadline)
    assert "delivery_expires_at" not in command.fingerprint_payload()
    bounded = replace(command, delivery_expires_at=NOW + timedelta(hours=1))
    assert bounded.fingerprint_payload() != command.fingerprint_payload()


def test_expired_due_work_never_renders_or_publishes(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    campaign, timers, command = _dated(db)
    assert command.delivery_expires_at is not None
    renderer = FakeRenderer()

    def forbidden_render(request: RenderRequest) -> RenderedMessage:
        raise AssertionError("Expired work reached the renderer")

    monkeypatch.setattr(renderer, "render", forbidden_render)
    trigger = timers.only_current_trigger()
    result = accept_due_work(
        db,
        tenant_id=TENANT_ID,
        trigger=trigger,
        timers=timers,
        renderer=renderer,
        senders=FakeSenderResolver(),
        idempotency_key="holiday-due",
        idempotency_expires_at=NOW + timedelta(days=7),
        accepted_at=command.delivery_expires_at,
    )
    assert result.status == "expired"
    replay = accept_due_work(
        db,
        tenant_id=TENANT_ID,
        trigger=trigger,
        timers=timers,
        renderer=renderer,
        senders=FakeSenderResolver(),
        idempotency_key="holiday-due",
        idempotency_expires_at=NOW + timedelta(days=7),
        accepted_at=command.delivery_expires_at,
    )
    assert replay.status == "expired" and replay.replayed
    assert db.scalars(select(OutboxEvent)).all() == []
    snapshot = campaign_snapshot(db, tenant_id=TENANT_ID, campaign_id=campaign.id)
    assert snapshot.delivery_expires_at == command.delivery_expires_at
    assert snapshot.counters.suppressed == 1
    assert len(snapshot.recipients[0].consent_receipts) == 2
    assert (
        snapshot.recipients[0].consent_receipts[-1].reason
        == "campaign_delivery_expired"
    )
    assert (
        snapshot.recipients[0].consent_receipts[-1].policy_owner == "dotmac_campaigns"
    )


def test_expiry_after_publication_stops_transport_and_keeps_consent_evidence(
    db: Session,
) -> None:
    campaign, timers, command = _dated(db)
    assert command.delivery_expires_at is not None
    result = accept_due_work(
        db,
        tenant_id=TENANT_ID,
        trigger=timers.only_current_trigger(),
        timers=timers,
        renderer=FakeRenderer(),
        senders=FakeSenderResolver(),
        idempotency_key="holiday-due",
        idempotency_expires_at=NOW + timedelta(days=7),
        accepted_at=NOW,
    )
    assert result.dispatch_id is not None
    before = authorize_delivery(
        db,
        tenant_id=TENANT_ID,
        dispatch_id=result.dispatch_id,
        evaluated_at=command.delivery_expires_at - timedelta(microseconds=1),
    )
    after = authorize_delivery(
        db,
        tenant_id=TENANT_ID,
        dispatch_id=result.dispatch_id,
        evaluated_at=command.delivery_expires_at,
    )
    assert before.allowed
    assert not after.allowed and after.reason == "campaign_delivery_expired"
    assert (
        campaign_snapshot(
            db, tenant_id=TENANT_ID, campaign_id=campaign.id
        ).counters.suppressed
        == 1
    )
    assert may_send(
        db,
        TENANT_ID,
        channel="email",
        address="person@example.com",
        category="campaign",
    )


def test_expiry_cannot_erase_an_already_delivered_fact(db: Session) -> None:
    campaign, timers, command = _dated(db)
    assert command.delivery_expires_at is not None
    result = accept_due_work(
        db,
        tenant_id=TENANT_ID,
        trigger=timers.only_current_trigger(),
        timers=timers,
        renderer=FakeRenderer(),
        senders=FakeSenderResolver(),
        idempotency_key="holiday-due",
        idempotency_expires_at=NOW + timedelta(days=7),
        accepted_at=NOW,
    )
    assert result.dispatch_id is not None
    record_observation(
        db,
        tenant_id=TENANT_ID,
        observation=Observation(
            dispatch_id=result.dispatch_id,
            source_owner="test",
            source_event_id="delivered",
            source_fingerprint="d" * 64,
            kind=ObservationKind.DELIVERY,
            delivery_state=DeliveryState.DELIVERED,
            occurred_at=NOW + timedelta(minutes=1),
        ),
        idempotency_expires_at=NOW + timedelta(days=7),
        recorded_at=NOW + timedelta(minutes=1),
        timers=timers,
    )
    assert not authorize_delivery(
        db,
        tenant_id=TENANT_ID,
        dispatch_id=result.dispatch_id,
        evaluated_at=command.delivery_expires_at,
    ).allowed
    snapshot = campaign_snapshot(db, tenant_id=TENANT_ID, campaign_id=campaign.id)
    assert snapshot.counters.delivered == 1
    assert snapshot.recipients[0].steps[0].delivery_state is DeliveryState.DELIVERED


def test_expired_stale_trigger_cannot_suppress_a_new_timer_generation(
    db: Session,
) -> None:
    campaign, timers, command = _dated(db)
    assert command.delivery_expires_at is not None
    stale = timers.only_current_trigger()
    pause_campaign(db, tenant_id=TENANT_ID, campaign_id=campaign.id, paused_at=NOW)
    resume_campaign(
        db,
        tenant_id=TENANT_ID,
        campaign_id=campaign.id,
        timers=timers,
        resumed_at=NOW + timedelta(seconds=1),
    )
    result = accept_due_work(
        db,
        tenant_id=TENANT_ID,
        trigger=stale,
        timers=timers,
        renderer=FakeRenderer(),
        senders=FakeSenderResolver(),
        idempotency_key="stale-dated",
        idempotency_expires_at=NOW + timedelta(days=7),
        accepted_at=command.delivery_expires_at,
    )
    assert result.status == "stale"
    assert (
        campaign_snapshot(
            db, tenant_id=TENANT_ID, campaign_id=campaign.id
        ).counters.suppressed
        == 0
    )
    assert timers.only_current_trigger().generation != stale.generation


def test_dated_campaign_cannot_resume_after_its_deadline(db: Session) -> None:
    campaign, timers, command = _dated(db)
    assert command.delivery_expires_at is not None
    pause_campaign(db, tenant_id=TENANT_ID, campaign_id=campaign.id, paused_at=NOW)
    from dotmac_campaigns import InvalidTransition

    with pytest.raises(InvalidTransition, match="deadline"):
        resume_campaign(
            db,
            tenant_id=TENANT_ID,
            campaign_id=campaign.id,
            timers=timers,
            resumed_at=command.delivery_expires_at,
        )


def test_next_send_window_cannot_push_a_dated_greeting_into_tomorrow(
    db: Session,
) -> None:
    campaign, timers, _ = _dated(db, window=(time(8), time(10)))
    result = accept_due_work(
        db,
        tenant_id=TENANT_ID,
        trigger=timers.only_current_trigger(),
        timers=timers,
        renderer=FakeRenderer(),
        senders=FakeSenderResolver(),
        idempotency_key="late-window",
        idempotency_expires_at=NOW + timedelta(days=7),
        accepted_at=NOW + timedelta(hours=3),
    )
    assert result.status == "delivery_window_closed"
    assert not db.scalars(select(OutboxEvent)).all()
    snapshot = campaign_snapshot(db, tenant_id=TENANT_ID, campaign_id=campaign.id)
    assert snapshot.counters.suppressed == 1
    assert (
        snapshot.recipients[0].consent_receipts[-1].reason
        == "campaign_delivery_window_closed"
    )


def test_changed_create_fingerprint_conflicts_instead_of_reusing_the_key(
    db: Session,
) -> None:
    campaign = _create(db)
    replay = _create(db)
    assert replay.id == campaign.id

    changed = _command()
    changed = CreateCampaign(**{**changed.as_dict(), "name": "Changed"})
    with pytest.raises(Exception, match="different request"):
        create_campaign(
            db,
            tenant_id=TENANT_ID,
            command=changed,
            idempotency_key="create-1",
            idempotency_expires_at=NOW + timedelta(days=7),
            recorded_at=NOW,
        )


def test_suppression_is_receipted_when_the_audience_snapshot_is_built(
    db: Session,
) -> None:
    campaign = _create(db)
    suppress(
        db,
        TENANT_ID,
        channel="email",
        address="person@example.com",
        reason="unsubscribe",
    )

    result = ingest_audience(
        db,
        tenant_id=TENANT_ID,
        campaign_id=campaign.id,
        batch=_audience(),
        idempotency_key="audience-1",
        idempotency_expires_at=NOW + timedelta(days=7),
        evaluated_at=NOW,
    )

    assert result.created == 1
    assert result.suppressed == 1
    timeline = campaign_snapshot(db, tenant_id=TENANT_ID, campaign_id=campaign.id)
    assert timeline.counters.suppressed == 1
    assert timeline.recipients[0].consent_receipts[0].phase == "audience"
    assert timeline.recipients[0].consent_receipts[0].allowed is False


def test_later_suppression_wins_before_delayed_delivery(db: Session) -> None:
    campaign = _create(db)
    ingest_audience(
        db,
        tenant_id=TENANT_ID,
        campaign_id=campaign.id,
        batch=_audience(),
        idempotency_key="audience-1",
        idempotency_expires_at=NOW + timedelta(days=7),
        evaluated_at=NOW,
    )
    timers = FakeTimerPort()
    schedule_campaign(
        db,
        tenant_id=TENANT_ID,
        campaign_id=campaign.id,
        timers=timers,
        idempotency_key="schedule-1",
        idempotency_expires_at=NOW + timedelta(days=7),
        recorded_at=NOW,
    )
    trigger = timers.only_current_trigger()

    suppress(
        db,
        TENANT_ID,
        channel="email",
        address="person@example.com",
        reason="complaint",
    )
    outcome = accept_due_work(
        db,
        tenant_id=TENANT_ID,
        trigger=trigger,
        timers=timers,
        renderer=FakeRenderer(),
        senders=FakeSenderResolver(),
        idempotency_key="due-1",
        idempotency_expires_at=NOW + timedelta(days=7),
        accepted_at=NOW,
    )

    assert outcome.status == "suppressed"
    assert db.scalars(select(OutboxEvent)).all() == []
    assert (
        campaign_snapshot(
            db, tenant_id=TENANT_ID, campaign_id=campaign.id
        ).counters.suppressed
        == 1
    )


def test_snapshot_and_steps_cannot_change_once_sending_begins(db: Session) -> None:
    campaign = _create(db)
    ingest_audience(
        db,
        tenant_id=TENANT_ID,
        campaign_id=campaign.id,
        batch=_audience(),
        idempotency_key="audience-1",
        idempotency_expires_at=NOW + timedelta(days=7),
        evaluated_at=NOW,
    )
    timers = FakeTimerPort()
    schedule_campaign(
        db,
        tenant_id=TENANT_ID,
        campaign_id=campaign.id,
        timers=timers,
        idempotency_key="schedule-1",
        idempotency_expires_at=NOW + timedelta(days=7),
        recorded_at=NOW,
    )
    accept_due_work(
        db,
        tenant_id=TENANT_ID,
        trigger=timers.only_current_trigger(),
        timers=timers,
        renderer=FakeRenderer(),
        senders=FakeSenderResolver(),
        idempotency_key="due-1",
        idempotency_expires_at=NOW + timedelta(days=7),
        accepted_at=NOW,
    )

    with pytest.raises(SnapshotImmutable):
        ingest_audience(
            db,
            tenant_id=TENANT_ID,
            campaign_id=campaign.id,
            batch=_audience("later@example.com"),
            idempotency_key="audience-2",
            idempotency_expires_at=NOW + timedelta(days=7),
            evaluated_at=NOW,
        )


def test_delivery_observation_schedules_only_the_immediate_successor(
    db: Session,
) -> None:
    campaign = _create(db)
    ingest_audience(
        db,
        tenant_id=TENANT_ID,
        campaign_id=campaign.id,
        batch=_audience(),
        idempotency_key="audience-1",
        idempotency_expires_at=NOW + timedelta(days=7),
        evaluated_at=NOW,
    )
    timers = FakeTimerPort()
    schedule_campaign(
        db,
        tenant_id=TENANT_ID,
        campaign_id=campaign.id,
        timers=timers,
        idempotency_key="schedule-1",
        idempotency_expires_at=NOW + timedelta(days=7),
        recorded_at=NOW,
    )
    accepted = accept_due_work(
        db,
        tenant_id=TENANT_ID,
        trigger=timers.only_current_trigger(),
        timers=timers,
        renderer=FakeRenderer(),
        senders=FakeSenderResolver(),
        idempotency_key="due-1",
        idempotency_expires_at=NOW + timedelta(days=7),
        accepted_at=NOW,
    )
    assert accepted.delivery_intent_id is not None

    recorded = record_observation(
        db,
        tenant_id=TENANT_ID,
        observation=Observation(
            dispatch_id=accepted.dispatch_id,
            kind=ObservationKind.DELIVERY,
            delivery_state=DeliveryState.DELIVERED,
            source_owner="dotmac_integrator",
            source_event_id="provider-event-1",
            source_fingerprint="b" * 64,
            occurred_at=NOW + timedelta(minutes=1),
        ),
        timers=timers,
        idempotency_expires_at=NOW + timedelta(days=30),
        recorded_at=NOW + timedelta(minutes=1),
    )

    assert recorded.replayed is False
    current = timers.current_triggers()
    assert len(current) == 1
    assert current[0].due_at == NOW + timedelta(minutes=1, days=2)


def test_duplicate_observation_is_a_replay_and_terminal_state_does_not_regress(
    db: Session,
) -> None:
    campaign = _create(db)
    ingest_audience(
        db,
        tenant_id=TENANT_ID,
        campaign_id=campaign.id,
        batch=_audience(),
        idempotency_key="audience-1",
        idempotency_expires_at=NOW + timedelta(days=7),
        evaluated_at=NOW,
    )
    timers = FakeTimerPort()
    schedule_campaign(
        db,
        tenant_id=TENANT_ID,
        campaign_id=campaign.id,
        timers=timers,
        idempotency_key="schedule-1",
        idempotency_expires_at=NOW + timedelta(days=7),
        recorded_at=NOW,
    )
    accepted = accept_due_work(
        db,
        tenant_id=TENANT_ID,
        trigger=timers.only_current_trigger(),
        timers=timers,
        renderer=FakeRenderer(),
        senders=FakeSenderResolver(),
        idempotency_key="due-1",
        idempotency_expires_at=NOW + timedelta(days=7),
        accepted_at=NOW,
    )
    delivered = Observation(
        dispatch_id=accepted.dispatch_id,
        kind=ObservationKind.DELIVERY,
        delivery_state=DeliveryState.DELIVERED,
        source_owner="dotmac_integrator",
        source_event_id="provider-event-1",
        source_fingerprint="b" * 64,
        occurred_at=NOW + timedelta(minutes=1),
    )
    first = record_observation(
        db,
        tenant_id=TENANT_ID,
        observation=delivered,
        timers=timers,
        idempotency_expires_at=NOW + timedelta(days=30),
        recorded_at=NOW + timedelta(minutes=1),
    )
    replay = record_observation(
        db,
        tenant_id=TENANT_ID,
        observation=delivered,
        timers=timers,
        idempotency_expires_at=NOW + timedelta(days=30),
        recorded_at=NOW + timedelta(minutes=2),
    )
    assert first.observation_id == replay.observation_id
    assert replay.replayed

    record_observation(
        db,
        tenant_id=TENANT_ID,
        observation=Observation(
            dispatch_id=accepted.dispatch_id,
            kind=ObservationKind.DELIVERY,
            delivery_state=DeliveryState.ACCEPTED,
            source_owner="dotmac_integrator",
            source_event_id="late-accepted",
            source_fingerprint="c" * 64,
            occurred_at=NOW,
        ),
        timers=timers,
        idempotency_expires_at=NOW + timedelta(days=30),
        recorded_at=NOW + timedelta(minutes=3),
    )
    snapshot = campaign_snapshot(db, tenant_id=TENANT_ID, campaign_id=campaign.id)
    assert snapshot.recipients[0].steps[0].delivery_state == DeliveryState.DELIVERED


def test_cancellation_stops_new_intents_without_erasing_history(db: Session) -> None:
    campaign = _create(db)
    ingest_audience(
        db,
        tenant_id=TENANT_ID,
        campaign_id=campaign.id,
        batch=_audience(),
        idempotency_key="audience-1",
        idempotency_expires_at=NOW + timedelta(days=7),
        evaluated_at=NOW,
    )
    timers = FakeTimerPort()
    schedule_campaign(
        db,
        tenant_id=TENANT_ID,
        campaign_id=campaign.id,
        timers=timers,
        idempotency_key="schedule-1",
        idempotency_expires_at=NOW + timedelta(days=7),
        recorded_at=NOW,
    )
    trigger = timers.only_current_trigger()
    cancel_campaign(
        db,
        tenant_id=TENANT_ID,
        campaign_id=campaign.id,
        timers=timers,
        reason="operator_request",
        cancelled_at=NOW,
    )

    assert campaign.status == CampaignStatus.CANCELLED.value
    outcome = accept_due_work(
        db,
        tenant_id=TENANT_ID,
        trigger=trigger,
        timers=timers,
        renderer=FakeRenderer(),
        senders=FakeSenderResolver(),
        idempotency_key="due-after-cancel",
        idempotency_expires_at=NOW + timedelta(days=7),
        accepted_at=NOW,
    )
    assert outcome.status == "cancelled"
    assert db.scalar(
        select(CampaignRecipient).where(CampaignRecipient.campaign_id == campaign.id)
    )
    assert db.scalars(select(OutboxEvent)).all() == []


def test_counter_drift_is_reported_then_rebuilt_from_recipient_facts(
    db: Session,
) -> None:
    campaign = _create(db)
    ingest_audience(
        db,
        tenant_id=TENANT_ID,
        campaign_id=campaign.id,
        batch=_audience(),
        idempotency_key="audience-1",
        idempotency_expires_at=NOW + timedelta(days=7),
        evaluated_at=NOW,
    )
    counter = db.scalar(
        select(CampaignCounter).where(CampaignCounter.campaign_id == campaign.id)
    )
    assert counter is not None
    counter.total_recipients = 99
    db.flush()

    drift = report_drift(db, tenant_id=TENANT_ID, campaign_id=campaign.id)
    assert drift.has_drift
    assert drift.fields["total_recipients"] == (99, 1)
    rebuild_counters(db, tenant_id=TENANT_ID, campaign_id=campaign.id, rebuilt_at=NOW)
    assert not report_drift(db, tenant_id=TENANT_ID, campaign_id=campaign.id).has_drift


def test_send_windows_preserve_sub_day_overnight_and_all_day_semantics() -> None:
    before_day_window = datetime(2026, 8, 18, 5, 30, tzinfo=UTC)
    assert next_send_at(
        before_day_window,
        timezone="Africa/Lagos",
        window_start=time(8),
        window_end=time(18),
    ) == datetime(2026, 8, 18, 7, 0, tzinfo=UTC)

    inside_overnight = datetime(2026, 8, 18, 22, 0, tzinfo=UTC)
    assert (
        next_send_at(
            inside_overnight,
            timezone="Africa/Lagos",
            window_start=time(20),
            window_end=time(6),
        )
        == inside_overnight
    )

    overnight_gap = datetime(2026, 8, 18, 10, 0, tzinfo=UTC)
    assert next_send_at(
        overnight_gap,
        timezone="Africa/Lagos",
        window_start=time(20),
        window_end=time(6),
    ) == datetime(2026, 8, 18, 19, 0, tzinfo=UTC)

    assert (
        next_send_at(
            overnight_gap,
            timezone="Africa/Lagos",
            window_start=time(8),
            window_end=time(8),
        )
        == overnight_gap
    )


def test_final_delivery_gate_revalidates_after_the_intent_was_published(
    db: Session,
) -> None:
    campaign, _, accepted = _publish_first_intent(db)
    suppress(
        db,
        TENANT_ID,
        channel="email",
        address="person@example.com",
        reason="complaint",
    )

    gate = authorize_delivery(
        db,
        tenant_id=TENANT_ID,
        dispatch_id=accepted.dispatch_id,
        evaluated_at=NOW + timedelta(minutes=1),
    )

    assert gate.allowed is False
    assert gate.reason == "complaint"
    snapshot = campaign_snapshot(db, tenant_id=TENANT_ID, campaign_id=campaign.id)
    assert snapshot.recipients[0].consent_receipts[-1].phase == "delivery"
    assert snapshot.recipients[0].steps[0].delivery_state == DeliveryState.SUPPRESSED


def test_click_implies_open_and_reply_emits_a_fact_for_the_sales_adapter(
    db: Session,
) -> None:
    campaign, timers, accepted = _publish_first_intent(db)
    record_observation(
        db,
        tenant_id=TENANT_ID,
        observation=Observation(
            dispatch_id=accepted.dispatch_id,
            kind=ObservationKind.CLICK,
            source_owner="dotmac_crm.tracking",
            source_event_id="click-1",
            source_fingerprint="d" * 64,
            occurred_at=NOW + timedelta(minutes=1),
        ),
        timers=timers,
        idempotency_expires_at=NOW + timedelta(days=30),
        recorded_at=NOW + timedelta(minutes=1),
    )
    record_observation(
        db,
        tenant_id=TENANT_ID,
        observation=Observation(
            dispatch_id=accepted.dispatch_id,
            kind=ObservationKind.REPLY,
            source_owner="dotmac_inbox",
            source_event_id="reply-1",
            source_fingerprint="e" * 64,
            occurred_at=NOW + timedelta(minutes=2),
            correlation_ref="conversation:opaque-9",
        ),
        timers=timers,
        idempotency_expires_at=NOW + timedelta(days=30),
        recorded_at=NOW + timedelta(minutes=2),
    )

    snapshot = campaign_snapshot(db, tenant_id=TENANT_ID, campaign_id=campaign.id)
    step = snapshot.recipients[0].steps[0]
    assert step.first_clicked_at is not None
    assert step.first_opened_at == step.first_clicked_at
    assert step.first_replied_at is not None
    response = db.scalar(select(CampaignResponse))
    assert response is not None
    assert response.correlation_ref == "conversation:opaque-9"
    assert db.scalar(
        select(OutboxEvent).where(OutboxEvent.event_type == "campaigns.response.v1")
    )
    facts = response_facts(db, tenant_id=TENANT_ID, campaign_id=campaign.id)
    assert facts[0].correlation_ref == "conversation:opaque-9"
    assert facts[0].kind == ObservationKind.REPLY

    published = delivery_intent(
        db, tenant_id=TENANT_ID, dispatch_id=accepted.dispatch_id
    )
    assert published.address_hash
    assert not hasattr(published, "address")


def test_unsubscribe_blocks_marketing_without_silencing_billing(db: Session) -> None:
    request_unsubscribe(
        db,
        tenant_id=TENANT_ID,
        command=UnsubscribeRequest(
            channel="email",
            address="person@example.com",
            source_owner="campaigns.unsubscribe_edge",
            source_event_id="unsubscribe-1",
            source_fingerprint="f" * 64,
            requested_at=NOW,
        ),
        idempotency_expires_at=NOW + timedelta(days=365),
    )

    assert not may_send(
        db,
        TENANT_ID,
        channel="email",
        address="person@example.com",
        category="campaign",
    )
    assert may_send(
        db,
        TENANT_ID,
        channel="email",
        address="person@example.com",
        category="billing",
    )


def test_explicit_privacy_deadline_scrubs_pii_but_keeps_hashed_evidence(
    db: Session,
) -> None:
    _, _, accepted = _publish_first_intent(db)
    assert (
        purge_expired_pii(
            db,
            tenant_id=TENANT_ID,
            before=NOW + timedelta(days=89),
            limit=10,
            scrubbed_at=NOW + timedelta(days=89),
        )
        == 0
    )
    assert (
        purge_expired_pii(
            db,
            tenant_id=TENANT_ID,
            before=NOW + timedelta(days=91),
            limit=10,
            scrubbed_at=NOW + timedelta(days=91),
        )
        == 2
    )
    recipient = db.scalar(select(CampaignRecipient))
    intent = db.get(CampaignDeliveryIntent, accepted.delivery_intent_id)
    assert recipient is not None and recipient.address is None
    assert recipient.address_hash
    assert intent is not None and intent.address is None
    assert intent.address_hash
    assert intent.rendered_body is None


@pytest.mark.parametrize("reason", list(RecipientStopReason))
@pytest.mark.parametrize("already_queued", [False, True])
def test_recipient_stop_blocks_reminder(
    db: Session, reason: RecipientStopReason, already_queued: bool
) -> None:
    campaign, timers, initial = _publish_first_intent(db)
    assert initial.dispatch_id is not None
    record_observation(
        db,
        tenant_id=TENANT_ID,
        observation=Observation(
            dispatch_id=initial.dispatch_id,
            kind=ObservationKind.DELIVERY,
            delivery_state=DeliveryState.DELIVERED,
            source_owner="delivery",
            source_event_id="first-message-delivered",
            source_fingerprint="a" * 64,
            occurred_at=NOW,
        ),
        timers=timers,
        recorded_at=NOW,
        idempotency_expires_at=NOW + timedelta(days=7),
    )
    trigger = timers.only_current_trigger()
    expires_at = NOW + timedelta(days=7)

    def accept_reminder() -> DueWorkResult:
        return accept_due_work(
            db,
            tenant_id=TENANT_ID,
            trigger=trigger,
            timers=timers,
            renderer=FakeRenderer(),
            senders=FakeSenderResolver(),
            idempotency_key="reminder-due",
            idempotency_expires_at=expires_at,
            accepted_at=trigger.due_at,
        )

    reminder = accept_reminder() if already_queued else None
    snapshot = campaign_snapshot(db, tenant_id=TENANT_ID, campaign_id=campaign.id)
    command = StopRecipient(
        recipient_id=snapshot.recipients[0].id,
        reason=reason,
        source_owner="sub.inbox"
        if reason is RecipientStopReason.REPLY
        else "sub.sales",
        source_event_id="stop-source-event",
        recorded_at=trigger.due_at,
    )
    assert not stop_recipient(db, tenant_id=TENANT_ID, command=command).already_stopped
    replay = stop_recipient(db, tenant_id=TENANT_ID, command=command)
    assert replay.already_stopped and replay.reason is reason

    if reminder is None:
        refused = accept_reminder()
        assert refused.status == "campaign_recipient_stopped"
        assert refused.dispatch_id is None
    else:
        assert reminder.dispatch_id is not None
        denied = authorize_delivery(
            db,
            tenant_id=TENANT_ID,
            dispatch_id=reminder.dispatch_id,
            evaluated_at=trigger.due_at,
        )
        assert not denied.allowed and denied.reason == "campaign_recipient_stopped"

    timeline = campaign_snapshot(db, tenant_id=TENANT_ID, campaign_id=campaign.id)
    assert timeline.recipients[0].steps[0].delivery_state is DeliveryState.DELIVERED


# ---------------------------------------------------------------------------
# a3 corrections: progression, pause, delivery gate, counters, outbox privacy.
# Each of these fails on a2.
# ---------------------------------------------------------------------------


def _digest(label: str) -> str:
    return hashlib.sha256(label.encode()).hexdigest()


def _step(
    position: int,
    *,
    advance: frozenset[DeliveryState] | None = None,
    channel: str = "email",
) -> SequenceStep:
    extra: dict[str, frozenset[DeliveryState]] = (
        {} if advance is None else {"advance_on": advance}
    )
    return SequenceStep(
        position=position,
        delay=timedelta(0) if position == 0 else timedelta(days=1),
        template_slug=f"template-{position}",
        template_channel=channel,
        **extra,
    )


def _address(channel: str, index: int) -> str:
    if channel == "sms":
        return f"+23480100{index:05d}"
    return f"person{index}@example.com"


def _build(
    db: Session,
    steps: tuple[SequenceStep, ...],
    *,
    recipients: int = 1,
    code: str = "seq",
    channel: str = "email",
    window: tuple[time, time] = (time.min, time.min),
    delivery_expires_at: datetime | None = None,
) -> tuple[Campaign, FakeTimerPort]:
    timers = FakeTimerPort()
    campaign = create_campaign(
        db,
        tenant_id=TENANT_ID,
        command=CreateCampaign(
            code=code,
            name=code.title(),
            kind=CampaignKind.ONE_TIME if len(steps) == 1 else CampaignKind.NURTURE,
            channel=channel,
            timezone="UTC",
            scheduled_at=NOW,
            send_window_start=window[0],
            send_window_end=window[1],
            sender_key="growth",
            steps=steps,
            evidence_expires_at=NOW + timedelta(days=365),
            pii_expires_at=NOW + timedelta(days=90),
            delivery_expires_at=delivery_expires_at,
        ),
        idempotency_key=f"{code}-create",
        idempotency_expires_at=NOW + timedelta(days=7),
        recorded_at=NOW,
    )
    ingest_audience(
        db,
        tenant_id=TENANT_ID,
        campaign_id=campaign.id,
        batch=AudienceBatch(
            source_owner="test.cohort",
            source_version="v1",
            source_fingerprint="a" * 64,
            eligibility_reason="fixture",
            candidates=tuple(
                AudienceCandidate(
                    source_subject_id=f"person-{index}",
                    channel=channel,
                    address=_address(channel, index),
                    context={"first_name": f"P{index}"},
                    eligibility_reason="fixture",
                )
                for index in range(recipients)
            ),
        ),
        idempotency_key=f"{code}-audience",
        idempotency_expires_at=NOW + timedelta(days=7),
        evaluated_at=NOW,
    )
    schedule_campaign(
        db,
        tenant_id=TENANT_ID,
        campaign_id=campaign.id,
        timers=timers,
        idempotency_key=f"{code}-schedule",
        idempotency_expires_at=NOW + timedelta(days=7),
        recorded_at=NOW,
    )
    return campaign, timers


def _rows(
    db: Session, campaign: Campaign, *, recipient_id: uuid.UUID | None = None
) -> list[CampaignRecipientStep]:
    statement = select(CampaignRecipientStep).where(
        CampaignRecipientStep.campaign_id == campaign.id
    )
    if recipient_id is not None:
        statement = statement.where(CampaignRecipientStep.recipient_id == recipient_id)
    return list(
        db.scalars(
            statement.order_by(
                CampaignRecipientStep.position, CampaignRecipientStep.created_at
            )
        )
    )


def _accept(
    db: Session,
    timers: FakeTimerPort,
    *,
    at: datetime = NOW,
    trigger_index: int = 0,
    renderer: FakeRenderer | None = None,
) -> DueWorkResult:
    return accept_due_work(
        db,
        tenant_id=TENANT_ID,
        trigger=timers.current_triggers()[trigger_index],
        timers=timers,
        renderer=renderer or FakeRenderer(),
        senders=FakeSenderResolver(),
        idempotency_key=uuid.uuid4().hex,
        idempotency_expires_at=NOW + timedelta(days=7),
        accepted_at=at,
    )


def _dispatch(result: DueWorkResult) -> uuid.UUID:
    assert result.dispatch_id is not None, result.status
    return result.dispatch_id


def _observe(
    db: Session,
    timers: FakeTimerPort,
    dispatch_id: uuid.UUID,
    state: DeliveryState,
    *,
    at: datetime,
) -> None:
    event_id = f"{state.value}-{uuid.uuid4().hex}"
    record_observation(
        db,
        tenant_id=TENANT_ID,
        observation=Observation(
            dispatch_id=dispatch_id,
            kind=ObservationKind.DELIVERY,
            delivery_state=state,
            source_owner="test.transport",
            source_event_id=event_id,
            source_fingerprint=_digest(event_id),
            occurred_at=at,
        ),
        timers=timers,
        idempotency_expires_at=NOW + timedelta(days=30),
        recorded_at=at,
    )


def _gate(db: Session, dispatch_id: uuid.UUID, *, at: datetime = NOW):
    return authorize_delivery(
        db, tenant_id=TENANT_ID, dispatch_id=dispatch_id, evaluated_at=at
    )


def _clean(db: Session, campaign: Campaign) -> None:
    drift = report_drift(db, tenant_id=TENANT_ID, campaign_id=campaign.id)
    assert not drift.has_drift, (dict(drift.fields), drift.missing_publications)


def _events(db: Session) -> list[OutboxEvent]:
    return list(db.scalars(select(OutboxEvent)))


def test_step_defaults_keep_first_step_fingerprints_and_accept_follow_ups() -> None:
    assert _step(0).advance_on == frozenset({DeliveryState.DELIVERED})
    assert _step(0).as_dict()["advance_on"] == ["delivered"]
    assert _step(1).advance_on == frozenset(
        {DeliveryState.ACCEPTED, DeliveryState.DELIVERED}
    )
    with pytest.raises(ContractError, match="complaint"):
        _step(1, advance=frozenset({DeliveryState.COMPLAINT}))
    with pytest.raises(ContractError, match="predecessor outcome"):
        _step(1, advance=frozenset())


def test_accepted_completes_a_one_time_campaign(db: Session) -> None:
    campaign, timers = _build(db, (_step(0),))
    dispatch_id = _dispatch(_accept(db, timers))
    _observe(
        db, timers, dispatch_id, DeliveryState.ACCEPTED, at=NOW + timedelta(minutes=1)
    )

    row = _rows(db, campaign)[0]
    assert row.status == RecipientStepStatus.RESOLVED.value
    assert row.delivery_state == DeliveryState.ACCEPTED.value
    assert campaign.status == CampaignStatus.COMPLETED.value
    counters = campaign_snapshot(
        db, tenant_id=TENANT_ID, campaign_id=campaign.id
    ).counters
    assert (counters.accepted, counters.pending) == (1, 0)
    _clean(db, campaign)


def test_accepted_schedules_the_default_follow_up(db: Session) -> None:
    campaign, timers = _build(db, (_step(0), _step(1)))
    dispatch_id = _dispatch(_accept(db, timers))
    at = NOW + timedelta(minutes=1)
    _observe(db, timers, dispatch_id, DeliveryState.ACCEPTED, at=at)

    triggers = timers.current_triggers()
    assert [t.identity.purpose for t in triggers] == ["delivery_due:1"]
    assert triggers[0].due_at == at + timedelta(days=1)
    rows = _rows(db, campaign)
    assert [row.status for row in rows] == ["resolved", "scheduled"]
    assert campaign.status == CampaignStatus.SENDING.value
    _clean(db, campaign)


def test_a_delivered_only_follow_up_waits_for_delivered(db: Session) -> None:
    campaign, timers = _build(
        db, (_step(0), _step(1, advance=frozenset({DeliveryState.DELIVERED})))
    )
    dispatch_id = _dispatch(_accept(db, timers))
    _observe(
        db, timers, dispatch_id, DeliveryState.ACCEPTED, at=NOW + timedelta(minutes=1)
    )
    waiting = _rows(db, campaign)
    assert len(waiting) == 1 and waiting[0].resolved_at is None
    assert waiting[0].delivery_state == DeliveryState.ACCEPTED.value
    assert timers.current_triggers() == []
    _clean(db, campaign)

    _observe(
        db, timers, dispatch_id, DeliveryState.DELIVERED, at=NOW + timedelta(minutes=2)
    )
    assert [t.identity.purpose for t in timers.current_triggers()] == ["delivery_due:1"]
    assert _rows(db, campaign)[0].delivery_state == DeliveryState.DELIVERED.value
    _clean(db, campaign)


def test_a_bounce_after_the_follow_up_is_scheduled_skips_it_and_completes(
    db: Session,
) -> None:
    campaign, timers = _build(db, (_step(0), _step(1)))
    dispatch_id = _dispatch(_accept(db, timers))
    _observe(
        db, timers, dispatch_id, DeliveryState.DELIVERED, at=NOW + timedelta(minutes=1)
    )
    _observe(
        db, timers, dispatch_id, DeliveryState.BOUNCED, at=NOW + timedelta(minutes=2)
    )
    trigger = timers.only_current_trigger()

    result = _accept(db, timers, at=trigger.due_at)

    assert result.status == "predecessor_not_permitted" and result.dispatch_id is None
    assert [event.event_type for event in _events(db)] == [
        "campaigns.delivery_intent.v2"
    ]
    rows = _rows(db, campaign)
    assert rows[1].status == RecipientStepStatus.SKIPPED_PREDECESSOR.value
    assert campaign.status == CampaignStatus.COMPLETED.value
    _clean(db, campaign)


@pytest.mark.parametrize(
    "case", ["stop", "expired", "window_closed", "consent", "scrubbed", "gate"]
)
def test_a_refusal_at_step_zero_skips_the_rest_and_completes(
    db: Session, case: str
) -> None:
    deadline = NOW + timedelta(hours=12)
    campaign, timers = _build(
        db,
        (
            _step(0),
            # A refusal outranks an advance rule that names a refusal state.
            _step(
                1,
                advance=frozenset({DeliveryState.DELIVERED, DeliveryState.SUPPRESSED}),
            ),
            _step(2),
        ),
        window=(time(8), time(10)) if case == "window_closed" else (time.min, time.min),
        delivery_expires_at=deadline if case in {"expired", "window_closed"} else None,
    )
    recipient_id = _rows(db, campaign)[0].recipient_id
    expected_status = {
        "stop": "campaign_recipient_stopped",
        "expired": "expired",
        "window_closed": "delivery_window_closed",
        "consent": "suppressed",
        "scrubbed": "recipient_pii_scrubbed",
    }
    if case == "stop":
        stop_recipient(
            db,
            tenant_id=TENANT_ID,
            command=StopRecipient(
                recipient_id=recipient_id,
                reason=RecipientStopReason.REPLY,
                source_owner="test.inbox",
                source_event_id="stop-1",
                recorded_at=NOW,
            ),
        )
    elif case == "scrubbed":
        assert (
            purge_expired_pii(
                db,
                tenant_id=TENANT_ID,
                before=NOW + timedelta(days=91),
                limit=10,
                scrubbed_at=NOW,
            )
            == 1
        )
    if case == "consent":
        suppress(
            db,
            TENANT_ID,
            channel="email",
            address="person0@example.com",
            reason="complaint",
        )
    accept_at = {
        "expired": deadline,
        "window_closed": NOW + timedelta(hours=3),
    }.get(case, NOW)

    result = _accept(db, timers, at=accept_at)

    if case == "gate":
        suppress(
            db,
            TENANT_ID,
            channel="email",
            address="person0@example.com",
            reason="complaint",
        )
        gate = _gate(db, _dispatch(result))
        assert gate.decision is DeliveryDecision.REFUSED and not gate.allowed
        assert gate.reason == "complaint"
    else:
        assert result.status == expected_status[case]
    rows = _rows(db, campaign)
    assert len(rows) == 3
    assert [row.status for row in rows[1:]] == ["skipped_predecessor"] * 2
    assert all(row.resolved_at is not None for row in rows)
    assert {t.identity.purpose for t in timers.current_triggers()} <= {"delivery_due:0"}
    assert campaign.status == CampaignStatus.COMPLETED.value
    _clean(db, campaign)


def test_a_paused_campaign_holds_the_gate_and_resume_republishes_one_dispatch(
    db: Session,
) -> None:
    campaign, timers = _build(db, (_step(0),))
    dispatch_id = _dispatch(_accept(db, timers))
    pause_campaign(db, tenant_id=TENANT_ID, campaign_id=campaign.id, paused_at=NOW)

    held = _gate(db, dispatch_id)

    assert held.decision is DeliveryDecision.HELD
    assert not held.allowed and held.message is None
    assert held.reason == "campaign_paused" and held.consent_receipt_id is None
    assert _rows(db, campaign)[0].status == RecipientStepStatus.DELIVERY_HELD.value
    phases = [
        receipt.phase
        for receipt in campaign_snapshot(
            db, tenant_id=TENANT_ID, campaign_id=campaign.id
        )
        .recipients[0]
        .consent_receipts
    ]
    assert sorted(phases) == ["audience", "delayed_step"]
    _clean(db, campaign)

    resume_campaign(
        db,
        tenant_id=TENANT_ID,
        campaign_id=campaign.id,
        timers=timers,
        resumed_at=NOW + timedelta(minutes=5),
    )
    published = [event.payload for event in _events(db)]
    assert published == [{"dispatch_id": str(dispatch_id)}] * 2
    assert _rows(db, campaign)[0].status == RecipientStepStatus.INTENT_PUBLISHED.value
    allowed = _gate(db, dispatch_id, at=NOW + timedelta(minutes=6))
    assert allowed.decision is DeliveryDecision.ALLOWED and allowed.allowed
    assert allowed.message is not None
    assert allowed.message.address == "person0@example.com"
    _clean(db, campaign)


def test_cancelling_a_paused_campaign_settles_a_held_delivery(db: Session) -> None:
    campaign, timers = _build(db, (_step(0),))
    dispatch_id = _dispatch(_accept(db, timers))
    pause_campaign(db, tenant_id=TENANT_ID, campaign_id=campaign.id, paused_at=NOW)
    assert _gate(db, dispatch_id).decision is DeliveryDecision.HELD

    cancel_campaign(
        db,
        tenant_id=TENANT_ID,
        campaign_id=campaign.id,
        timers=timers,
        reason="operator_request",
        cancelled_at=NOW + timedelta(minutes=1),
    )

    row = _rows(db, campaign)[0]
    assert row.status == RecipientStepStatus.CANCELLED.value
    assert row.resolved_at is not None
    assert not _gate(db, dispatch_id, at=NOW + timedelta(minutes=2)).allowed
    _clean(db, campaign)


def test_the_gate_refuses_a_recipient_whose_address_was_scrubbed(
    db: Session,
) -> None:
    campaign, timers = _build(db, (_step(0),))
    dispatch_id = _dispatch(_accept(db, timers))
    assert (
        purge_expired_pii(
            db,
            tenant_id=TENANT_ID,
            before=NOW + timedelta(days=91),
            limit=10,
            scrubbed_at=NOW + timedelta(minutes=1),
        )
        == 2
    )

    gate = _gate(db, dispatch_id, at=NOW + timedelta(minutes=2))

    assert gate.decision is DeliveryDecision.REFUSED and not gate.allowed
    assert gate.reason == "recipient_pii_scrubbed" and gate.message is None
    receipt = db.scalar(
        select(CampaignConsentReceipt).where(
            CampaignConsentReceipt.id == gate.consent_receipt_id
        )
    )
    assert receipt is not None and receipt.policy_owner == "dotmac_campaigns"
    assert _rows(db, campaign)[0].delivery_state == DeliveryState.SUPPRESSED.value
    _clean(db, campaign)


@pytest.mark.parametrize("action", ["unsubscribe", "cancel"])
def test_a_late_gate_call_never_rewrites_a_delivered_step(
    db: Session, action: str
) -> None:
    campaign, timers = _build(db, (_step(0), _step(1)))
    dispatch_id = _dispatch(_accept(db, timers))
    _observe(
        db, timers, dispatch_id, DeliveryState.DELIVERED, at=NOW + timedelta(minutes=1)
    )
    if action == "unsubscribe":
        suppress(
            db,
            TENANT_ID,
            channel="email",
            address="person0@example.com",
            reason="unsubscribe",
        )
    else:
        cancel_campaign(
            db,
            tenant_id=TENANT_ID,
            campaign_id=campaign.id,
            timers=timers,
            reason="operator_request",
            cancelled_at=NOW + timedelta(minutes=2),
        )
    before = campaign_snapshot(db, tenant_id=TENANT_ID, campaign_id=campaign.id)

    gate = _gate(db, dispatch_id, at=NOW + timedelta(minutes=3))

    assert not gate.allowed and gate.decision is DeliveryDecision.REFUSED
    assert gate.reason == (
        "dispatch_already_settled" if action == "unsubscribe" else "campaign_cancelled"
    )
    after = campaign_snapshot(db, tenant_id=TENANT_ID, campaign_id=campaign.id)
    assert after.counters == before.counters
    first = after.recipients[0].steps[0]
    assert first.delivery_state is DeliveryState.DELIVERED
    assert first.status is RecipientStepStatus.RESOLVED
    _clean(db, campaign)


def test_an_observation_after_cancel_schedules_no_timer(db: Session) -> None:
    campaign, timers = _build(db, (_step(0), _step(1)))
    dispatch_id = _dispatch(_accept(db, timers))
    cancel_campaign(
        db,
        tenant_id=TENANT_ID,
        campaign_id=campaign.id,
        timers=timers,
        reason="operator_request",
        cancelled_at=NOW + timedelta(minutes=1),
    )

    _observe(
        db, timers, dispatch_id, DeliveryState.DELIVERED, at=NOW + timedelta(minutes=2)
    )

    assert timers.current_triggers() == []
    rows = _rows(db, campaign)
    assert rows[1].status == RecipientStepStatus.SKIPPED_PREDECESSOR.value
    _clean(db, campaign)


def test_a_same_timestamp_gate_redelivery_returns_the_same_receipt(
    db: Session,
) -> None:
    campaign, timers = _build(db, (_step(0),))
    dispatch_id = _dispatch(_accept(db, timers))

    first = _gate(db, dispatch_id, at=NOW + timedelta(minutes=1))
    second = _gate(db, dispatch_id, at=NOW + timedelta(minutes=1))

    assert first.allowed and second.allowed
    assert first.consent_receipt_id == second.consent_receipt_id
    delivery_receipts = db.scalar(
        select(func.count())
        .select_from(CampaignConsentReceipt)
        .where(CampaignConsentReceipt.phase == "delivery")
    )
    assert delivery_receipts == 1
    _clean(db, campaign)


def test_outbox_and_results_carry_no_address_content_or_sender_text(
    db: Session,
) -> None:
    campaign, timers = _build(db, (_step(0),))
    result = _accept(db, timers, renderer=FakeRenderer(include_html=True))
    dispatch_id = _dispatch(result)
    gate = _gate(db, dispatch_id)

    events = _events(db)
    assert [event.payload for event in events] == [{"dispatch_id": str(dispatch_id)}]
    assert events[0].event_type == "campaigns.delivery_intent.v2"
    assert events[0].correlation_id == str(dispatch_id)
    assert gate.message is not None
    sensitive = [
        gate.message.address,
        gate.message.subject,
        gate.message.body,
        gate.message.html,
        gate.message.sender_address,
        gate.message.sender_display_name,
    ]
    assert all(sensitive)
    exposed = json.dumps([event.payload for event in events]) + repr(gate)
    exposed += repr(gate.message)
    for text in sensitive:
        assert text is not None and text not in exposed
    assert "campaigns.delivery_intent.v1" not in {e.event_type for e in events}
    _clean(db, campaign)


def test_html_round_trips_through_the_gate_and_the_purge_clears_it(
    db: Session,
) -> None:
    campaign, timers = _build(db, (_step(0),))
    result = _accept(db, timers, renderer=FakeRenderer(include_html=True))
    gate = _gate(db, _dispatch(result))

    assert gate.message is not None
    assert gate.message.body == "Rendered template-0 first_name=P0"
    assert gate.message.html == "<p>Rendered template-0 first_name=P0</p>"
    intent = db.get(CampaignDeliveryIntent, result.delivery_intent_id)
    assert intent is not None and intent.rendered_html == gate.message.html

    purge_expired_pii(
        db,
        tenant_id=TENANT_ID,
        before=NOW + timedelta(days=91),
        limit=10,
        scrubbed_at=NOW + timedelta(days=91),
    )
    assert intent.rendered_html is None and intent.rendered_body is None
    _clean(db, campaign)


def test_html_on_a_non_email_campaign_is_refused_before_the_intent_is_written(
    db: Session,
) -> None:
    campaign, timers = _build(
        db, (_step(0, channel="sms"),), code="sms-html", channel="sms"
    )
    with pytest.raises(CampaignError, match="email channel"):
        _accept(db, timers, renderer=FakeRenderer(include_html=True))
    assert db.scalars(select(CampaignDeliveryIntent)).all() == []
    assert _events(db) == []
    assert _rows(db, campaign)[0].status == RecipientStepStatus.SCHEDULED.value
    with pytest.raises(ContractError, match="html"):
        RenderedMessage(
            template_revision="r1",
            subject=None,
            body="text",
            fingerprint_sha256="a" * 64,
            html="",
        )


def test_text_only_fingerprints_are_unchanged_from_a2(db: Session) -> None:
    rendered = FakeRenderer().render(
        RenderRequest(
            tenant_id=TENANT_ID,
            template_slug="welcome-one",
            channel="email",
            context={"first_name": "Ada"},
        )
    )
    # Digest of the a2 renderer input, pinned so a text-only message cannot move.
    assert (
        rendered.fingerprint_sha256
        == "160c78cc6462574e56f42384e32ce619dd3cc71e22dfc59cde51eb67c0210540"
    )
    assert rendered.html is None

    campaign, timers = _build(db, (_step(0),))
    result = _accept(db, timers)
    intent = db.get(CampaignDeliveryIntent, result.delivery_intent_id)
    recipient = db.scalar(select(CampaignRecipient))
    assert intent is not None and recipient is not None
    from dotmac_campaigns.contracts import fingerprint

    assert intent.rendered_html is None
    assert intent.request_fingerprint == fingerprint(
        {
            "campaign_id": campaign.id,
            "recipient_step_id": intent.recipient_step_id,
            "recipient_snapshot": recipient.snapshot_fingerprint,
            "sender": intent.sender_fingerprint,
            "rendered": intent.rendered_fingerprint,
        }
    )


def test_a_complaint_stops_the_follow_up_counts_as_delivered_and_never_reopens(
    db: Session,
) -> None:
    campaign, timers = _build(db, (_step(0), _step(1)))
    dispatch_id = _dispatch(_accept(db, timers))
    _observe(
        db, timers, dispatch_id, DeliveryState.DELIVERED, at=NOW + timedelta(minutes=1)
    )
    _observe(
        db, timers, dispatch_id, DeliveryState.COMPLAINT, at=NOW + timedelta(minutes=2)
    )
    counters = campaign_snapshot(
        db, tenant_id=TENANT_ID, campaign_id=campaign.id
    ).counters
    assert (counters.delivered, counters.failed) == (1, 0)

    trigger = timers.only_current_trigger()
    result = _accept(db, timers, at=trigger.due_at)

    assert result.status == "predecessor_not_permitted"
    assert campaign.status == CampaignStatus.COMPLETED.value
    _observe(
        db, timers, dispatch_id, DeliveryState.BOUNCED, at=NOW + timedelta(minutes=3)
    )
    assert _rows(db, campaign)[0].delivery_state == DeliveryState.COMPLAINT.value
    assert campaign.status == CampaignStatus.COMPLETED.value
    _clean(db, campaign)


def test_a_complaint_before_delivery_settles_the_step_and_skips_the_chain(
    db: Session,
) -> None:
    campaign, timers = _build(db, (_step(0), _step(1)), code="complaint-first")
    dispatch_id = _dispatch(_accept(db, timers))
    _observe(
        db, timers, dispatch_id, DeliveryState.COMPLAINT, at=NOW + timedelta(minutes=1)
    )
    assert timers.current_triggers() == []
    assert campaign.status == CampaignStatus.COMPLETED.value
    assert (
        _rows(db, campaign)[1].status == RecipientStepStatus.SKIPPED_PREDECESSOR.value
    )
    _clean(db, campaign)


def test_a_campaign_with_no_eligible_recipient_completes_at_schedule(
    db: Session,
) -> None:
    campaign = create_campaign(
        db,
        tenant_id=TENANT_ID,
        command=replace(_command(), code="nobody"),
        idempotency_key="nobody-create",
        idempotency_expires_at=NOW + timedelta(days=7),
        recorded_at=NOW,
    )
    suppress(
        db,
        TENANT_ID,
        channel="email",
        address="person@example.com",
        reason="unsubscribe",
    )
    ingest_audience(
        db,
        tenant_id=TENANT_ID,
        campaign_id=campaign.id,
        batch=_audience(),
        idempotency_key="nobody-audience",
        idempotency_expires_at=NOW + timedelta(days=7),
        evaluated_at=NOW,
    )

    scheduled = schedule_campaign(
        db,
        tenant_id=TENANT_ID,
        campaign_id=campaign.id,
        timers=FakeTimerPort(),
        idempotency_key="nobody-schedule",
        idempotency_expires_at=NOW + timedelta(days=7),
        recorded_at=NOW,
    )

    assert scheduled.status == CampaignStatus.COMPLETED.value
    _clean(db, campaign)


def test_repair_progression_heals_a2_rows_and_is_a_no_op_the_second_time(
    db: Session,
) -> None:
    accepted, accepted_timers = _build(db, (_step(0), _step(1)), code="a2-accepted")
    stuck, stuck_timers = _build(db, (_step(0), _step(1)), code="a2-stuck")

    # a2 left an accepted step unresolved with no way to move. These rows use
    # the new {accepted, delivered} successor default; a2's stored default was
    # {delivered}, which repair leaves waiting (see the stored-delivered test).
    _accept(db, accepted_timers)
    waiting = _rows(db, accepted)[0]
    waiting.delivery_state = DeliveryState.ACCEPTED.value
    # a2 also left a delivered step with its successor never written.
    _accept(db, stuck_timers)
    delivered = _rows(db, stuck)[0]
    delivered.status = RecipientStepStatus.RESOLVED.value
    delivered.delivery_state = DeliveryState.DELIVERED.value
    delivered.resolved_at = NOW + timedelta(minutes=1)
    for campaign in (accepted, stuck):
        rebuild_counters(
            db, tenant_id=TENANT_ID, campaign_id=campaign.id, rebuilt_at=NOW
        )

    for campaign, repair_timers in (
        (accepted, accepted_timers),
        (stuck, stuck_timers),
    ):
        first = repair_progression(
            db,
            tenant_id=TENANT_ID,
            campaign_id=campaign.id,
            timers=repair_timers,
            repaired_at=NOW + timedelta(hours=1),
            limit=50,
        )
        assert first.settled + first.successors_written == 1
        rows = _rows(db, campaign)
        assert [row.position for row in rows] == [0, 1]
        assert rows[1].status == RecipientStepStatus.SCHEDULED.value
        second = repair_progression(
            db,
            tenant_id=TENANT_ID,
            campaign_id=campaign.id,
            timers=repair_timers,
            repaired_at=NOW + timedelta(hours=2),
            limit=50,
        )
        assert (second.settled, second.successors_written) == (0, 0)
        assert len(_rows(db, campaign)) == 2
        _clean(db, campaign)


@pytest.mark.parametrize("first", [DeliveryState.ACCEPTED, DeliveryState.DELIVERED])
@pytest.mark.parametrize("late", [DeliveryState.SUPPRESSED, DeliveryState.CANCELLED])
def test_a_late_refusal_never_erases_a_settled_accepted_or_delivered_fact(
    db: Session, first: DeliveryState, late: DeliveryState
) -> None:
    campaign, timers = _build(db, (_step(0),))
    dispatch_id = _dispatch(_accept(db, timers))
    _observe(db, timers, dispatch_id, first, at=NOW + timedelta(minutes=1))
    before = campaign_snapshot(db, tenant_id=TENANT_ID, campaign_id=campaign.id)
    _clean(db, campaign)

    _observe(db, timers, dispatch_id, late, at=NOW + timedelta(minutes=2))

    row = _rows(db, campaign)[0]
    assert row.delivery_state == first.value
    assert row.status == RecipientStepStatus.RESOLVED.value
    after = campaign_snapshot(db, tenant_id=TENANT_ID, campaign_id=campaign.id)
    assert after.counters == before.counters
    _clean(db, campaign)


def test_a_delivery_observation_lifts_a_hold_only_once_transport_took_the_message(
    db: Session,
) -> None:
    campaign, timers = _build(
        db, (_step(0), _step(1, advance=frozenset({DeliveryState.DELIVERED})))
    )
    dispatch_id = _dispatch(_accept(db, timers))
    pause_campaign(db, tenant_id=TENANT_ID, campaign_id=campaign.id, paused_at=NOW)
    assert _gate(db, dispatch_id).decision is DeliveryDecision.HELD

    _observe(
        db,
        timers,
        dispatch_id,
        DeliveryState.INTENT_PUBLISHED,
        at=NOW + timedelta(minutes=1),
    )
    assert _rows(db, campaign)[0].status == RecipientStepStatus.DELIVERY_HELD.value

    _observe(
        db, timers, dispatch_id, DeliveryState.ACCEPTED, at=NOW + timedelta(minutes=2)
    )
    assert _rows(db, campaign)[0].status == RecipientStepStatus.INTENT_PUBLISHED.value
    _clean(db, campaign)


def test_completion_and_counter_times_use_the_recorded_time_not_the_providers(
    db: Session,
) -> None:
    campaign, timers = _build(db, (_step(0),))
    dispatch_id = _dispatch(_accept(db, timers))
    occurred = NOW + timedelta(hours=1)
    recorded = NOW + timedelta(hours=2)
    event_id = f"skew-{uuid.uuid4().hex}"
    record_observation(
        db,
        tenant_id=TENANT_ID,
        observation=Observation(
            dispatch_id=dispatch_id,
            kind=ObservationKind.DELIVERY,
            delivery_state=DeliveryState.DELIVERED,
            source_owner="test.transport",
            source_event_id=event_id,
            source_fingerprint=_digest(event_id),
            occurred_at=occurred,
        ),
        timers=timers,
        idempotency_expires_at=NOW + timedelta(days=30),
        recorded_at=recorded,
    )

    db.refresh(campaign)
    assert campaign.completed_at is not None
    assert campaign.completed_at.replace(tzinfo=None) == recorded.replace(tzinfo=None)
    assert _rows(db, campaign)[0].resolved_at.replace(tzinfo=None) == occurred.replace(
        tzinfo=None
    )
    _clean(db, campaign)


def test_a_redelivered_trigger_for_a_stopped_recipient_leaves_a_published_step_alone(
    db: Session,
) -> None:
    campaign, timers = _build(db, (_step(0),))
    trigger = timers.current_triggers()[0]
    _accept(db, timers)
    recipient_id = _rows(db, campaign)[0].recipient_id
    stop_recipient(
        db,
        tenant_id=TENANT_ID,
        command=StopRecipient(
            recipient_id=recipient_id,
            reason=RecipientStopReason.REPLY,
            source_owner="test.inbox",
            source_event_id="stop-late",
            recorded_at=NOW + timedelta(minutes=1),
        ),
    )

    replay = accept_due_work(
        db,
        tenant_id=TENANT_ID,
        trigger=trigger,
        timers=timers,
        renderer=FakeRenderer(),
        senders=FakeSenderResolver(),
        idempotency_key=uuid.uuid4().hex,
        idempotency_expires_at=NOW + timedelta(days=7),
        accepted_at=NOW + timedelta(minutes=2),
    )

    assert replay.status == "campaign_recipient_stopped"
    row = _rows(db, campaign)[0]
    assert row.status == RecipientStepStatus.INTENT_PUBLISHED.value
    assert row.resolved_at is None
    _clean(db, campaign)


def test_an_unregistered_campaign_category_fails_closed_instead_of_allowing(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, timers = _build(db, (_step(0),))
    monkeypatch.setattr(kernel_consent, "_MARKETING_CATEGORIES", set())

    with pytest.raises(CampaignError, match="not registered as marketing"):
        _accept(db, timers)


def test_the_gate_fails_closed_when_the_campaign_category_is_unregistered(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    campaign, timers = _build(db, (_step(0),))
    dispatch_id = _dispatch(_accept(db, timers))
    monkeypatch.setattr(kernel_consent, "_MARKETING_CATEGORIES", set())

    with pytest.raises(CampaignError, match="not registered as marketing"):
        _gate(db, dispatch_id, at=NOW + timedelta(minutes=1))
    assert _rows(db, campaign)[0].resolved_at is None


def test_repair_missing_publications_republishes_a_v1_intent_as_a_pointer(
    db: Session,
) -> None:
    campaign, timers = _build(db, (_step(0),))
    dispatch_id = _dispatch(_accept(db, timers))
    intent = db.scalars(select(CampaignDeliveryIntent)).one()
    v1 = db.get(OutboxEvent, intent.outbox_event_id)
    assert v1 is not None
    v1.event_type = "campaigns.delivery_intent.v1"
    v1.payload = {"dispatch_id": str(dispatch_id), "address": "person0@example.com"}
    db.flush()
    drift = report_drift(db, tenant_id=TENANT_ID, campaign_id=campaign.id)
    assert drift.missing_publications == (intent.id,)

    repaired = repair_missing_publications(
        db, tenant_id=TENANT_ID, campaign_id=campaign.id, repaired_at=NOW
    )

    assert repaired == 1
    db.refresh(intent)
    fresh = db.get(OutboxEvent, intent.outbox_event_id)
    assert fresh is not None and fresh.id != v1.id
    assert fresh.event_type == "campaigns.delivery_intent.v2"
    assert fresh.payload == {"dispatch_id": str(dispatch_id)}
    _clean(db, campaign)
    assert (
        repair_missing_publications(
            db, tenant_id=TENANT_ID, campaign_id=campaign.id, repaired_at=NOW
        )
        == 0
    )


def test_repair_does_not_schedule_a_follow_up_for_a_refused_a2_row(
    db: Session,
) -> None:
    campaign, timers = _build(
        db,
        (
            _step(0),
            _step(
                1,
                advance=frozenset({DeliveryState.SUPPRESSED, DeliveryState.DELIVERED}),
            ),
        ),
    )
    _accept(db, timers)
    refused = _rows(db, campaign)[0]
    refused.status = RecipientStepStatus.SUPPRESSED.value
    refused.delivery_state = DeliveryState.SUPPRESSED.value
    refused.resolved_at = NOW
    rebuild_counters(db, tenant_id=TENANT_ID, campaign_id=campaign.id, rebuilt_at=NOW)

    result = repair_progression(
        db,
        tenant_id=TENANT_ID,
        campaign_id=campaign.id,
        timers=timers,
        repaired_at=NOW + timedelta(hours=1),
        limit=50,
    )

    assert result.successors_written == 1
    rows = _rows(db, campaign)
    assert rows[1].status == RecipientStepStatus.SKIPPED_PREDECESSOR.value
    assert timers.current_triggers() == []
    _clean(db, campaign)


def test_repair_leaves_stored_delivered_only_steps_waiting_and_never_rewrites_them(
    db: Session,
) -> None:
    campaign, timers = _build(
        db,
        (
            _step(0),
            _step(1, advance=frozenset({DeliveryState.DELIVERED})),
            _step(2),
        ),
        recipients=3,
        code="a2-stored",
    )
    triggers = list(timers.current_triggers())
    assert len(triggers) == 3
    results = [
        accept_due_work(
            db,
            tenant_id=TENANT_ID,
            trigger=trigger,
            timers=timers,
            renderer=FakeRenderer(),
            senders=FakeSenderResolver(),
            idempotency_key=uuid.uuid4().hex,
            idempotency_expires_at=NOW + timedelta(days=7),
            accepted_at=NOW,
        )
        for trigger in triggers
    ]
    # Recipient 2 reaches position 1 and the transport accepts that message.
    _observe(
        db,
        timers,
        _dispatch(results[2]),
        DeliveryState.DELIVERED,
        at=NOW + timedelta(minutes=1),
    )
    follow_up = [
        t for t in timers.current_triggers() if t.identity.purpose == "delivery_due:1"
    ]
    assert len(follow_up) == 1
    second = accept_due_work(
        db,
        tenant_id=TENANT_ID,
        trigger=follow_up[0],
        timers=timers,
        renderer=FakeRenderer(),
        senders=FakeSenderResolver(),
        idempotency_key=uuid.uuid4().hex,
        idempotency_expires_at=NOW + timedelta(days=7),
        accepted_at=NOW + timedelta(days=2),
    )
    assert second.dispatch_id is not None
    rows = _rows(db, campaign)
    position0 = [row for row in rows if row.position == 0 and row.resolved_at is None]
    position1 = [row for row in rows if row.position == 1]
    assert len(position0) == 2 and len(position1) == 1
    # a2 left both position-0 rows accepted and unresolved: their successor
    # requires `delivered`, so no accepted receipt may settle them. Neither may
    # their number ever hide the position-1 row that can settle.
    for row in (*position0, *position1):
        row.delivery_state = DeliveryState.ACCEPTED.value
    rebuild_counters(db, tenant_id=TENANT_ID, campaign_id=campaign.id, rebuilt_at=NOW)

    first = repair_progression(
        db,
        tenant_id=TENANT_ID,
        campaign_id=campaign.id,
        timers=timers,
        repaired_at=NOW + timedelta(days=3),
        limit=2,
    )

    assert first.settled == 1
    rows = _rows(db, campaign)
    assert sum(1 for row in rows if row.position == 0 and row.resolved_at is None) == 2
    assert all(row.position != 1 or row.resolved_at is not None for row in rows)
    stored = db.scalars(select(CampaignStep).where(CampaignStep.position == 1)).one()
    assert list(stored.advance_on) == ["delivered"]
    second_run = repair_progression(
        db,
        tenant_id=TENANT_ID,
        campaign_id=campaign.id,
        timers=timers,
        repaired_at=NOW + timedelta(days=4),
        limit=2,
    )
    assert second_run.settled == 0
    _clean(db, campaign)


def test_resume_locks_held_intents_in_intent_id_order_like_the_purge(
    db: Session,
) -> None:
    campaign, timers = _build(db, (_step(0),), recipients=3, code="held-order")
    dispatches = [_dispatch(_accept(db, timers)) for _ in range(3)]
    pause_campaign(db, tenant_id=TENANT_ID, campaign_id=campaign.id, paused_at=NOW)
    for dispatch_id in dispatches:
        assert _gate(db, dispatch_id).decision is DeliveryDecision.HELD
    db.flush()

    resume_campaign(
        db,
        tenant_id=TENANT_ID,
        campaign_id=campaign.id,
        timers=timers,
        resumed_at=NOW + timedelta(minutes=5),
    )

    # The purge locks intents in id order without the campaign lock; any other
    # order in the held query can deadlock against it. The Postgres isolation
    # test covers the race itself; this pins the declared order.
    source = inspect.getsource(campaigns_service.resume_campaign)
    held_query = source.split("RecipientStepStatus.DELIVERY_HELD.value,", 1)[1]
    assert ".order_by(CampaignDeliveryIntent.id)" in held_query.split(".all()", 1)[0]
    assert "CampaignRecipientStep.id)" not in held_query.split(".all()", 1)[0]
    assert len(_events(db)) == 6  # three published, three republished
    _clean(db, campaign)


@contextmanager
def _query_log(db: Session) -> Iterator[list[str]]:
    statements: list[str] = []

    def record(conn, cursor, statement, parameters, context, executemany) -> None:
        statements.append(statement)

    engine = db.get_bind()
    event.listen(engine, "before_cursor_execute", record)
    try:
        yield statements
    finally:
        event.remove(engine, "before_cursor_execute", record)


def _measure(db: Session, call: Callable[[], object]) -> int:
    db.flush()
    with _query_log(db) as statements:
        call()
        db.flush()
    return len(statements)


# Query ceilings from the a3 design. Equality between the small and the large
# campaign is the real guard against per-row work; a ceiling only bounds cost.
_CAPS = {
    "accept_due_work": 25,
    "record_observation": 25,
    "authorize_delivery": 25,
    "rebuild_counters": 8,
    "report_drift": 8,
    "campaign_snapshot": 6,
    "recipient_timeline": 4,
    "list_campaigns": 4,
    "campaign_overview": 4,
    "list_campaign_recipients": 4,
}


def _assert_constant(name: str, small: int, large: int) -> None:
    warnings.warn(
        f"campaigns query count {name}: 3 recipients={small} 60 recipients={large} "
        f"cap={_CAPS[name]}",
        stacklevel=2,
    )
    assert small == large, f"{name} grows with the audience: {small} vs {large}"
    assert small <= _CAPS[name], f"{name} used {small} queries, cap {_CAPS[name]}"


def _sized_campaigns(db: Session) -> list[tuple[Campaign, FakeTimerPort]]:
    return [
        _build(db, (_step(0), _step(1)), recipients=3, code="small"),
        _build(db, (_step(0), _step(1)), recipients=60, code="large"),
    ]


def test_hot_paths_cost_the_same_for_three_recipients_and_sixty(db: Session) -> None:
    accept_counts: list[int] = []
    results: list[DueWorkResult] = []
    sized = _sized_campaigns(db)
    for _campaign_row, timers in sized:
        accept_counts.append(
            _measure(db, lambda t=timers: results.append(_accept(db, t)))
        )
    _assert_constant("accept_due_work", *accept_counts)

    gate_counts: list[int] = []
    for result in results:
        gate_counts.append(
            _measure(
                db,
                lambda r=result: _gate(db, _dispatch(r), at=NOW + timedelta(minutes=2)),
            )
        )
    _assert_constant("authorize_delivery", *gate_counts)

    observe_counts: list[int] = []
    for (_, timers), result in zip(sized, results, strict=True):
        observe_counts.append(
            _measure(
                db,
                lambda t=timers, r=result: _observe(
                    db,
                    t,
                    _dispatch(r),
                    DeliveryState.ACCEPTED,
                    at=NOW + timedelta(minutes=1),
                ),
            )
        )
    _assert_constant("record_observation", *observe_counts)

    for campaign, _timers in sized:
        _clean(db, campaign)


def test_counters_and_reads_cost_the_same_for_three_recipients_and_sixty(
    db: Session,
) -> None:
    sized = _sized_campaigns(db)
    ids = [campaign.id for campaign, _ in sized]
    recipients = [
        db.scalar(
            select(CampaignRecipient.id).where(CampaignRecipient.campaign_id == i)
        )
        for i in ids
    ]
    probes: dict[str, Callable[[uuid.UUID, uuid.UUID], object]] = {
        "rebuild_counters": lambda c, r: rebuild_counters(
            db, tenant_id=TENANT_ID, campaign_id=c, rebuilt_at=NOW
        ),
        "report_drift": lambda c, r: report_drift(
            db, tenant_id=TENANT_ID, campaign_id=c
        ),
        "campaign_snapshot": lambda c, r: campaign_snapshot(
            db, tenant_id=TENANT_ID, campaign_id=c
        ),
        "recipient_timeline": lambda c, r: recipient_timeline(
            db, tenant_id=TENANT_ID, recipient_id=r, campaign_id=c
        ),
        "list_campaigns": lambda c, r: list_campaigns(db, tenant_id=TENANT_ID),
        "campaign_overview": lambda c, r: campaign_overview(
            db, tenant_id=TENANT_ID, campaign_id=c
        ),
        "list_campaign_recipients": lambda c, r: list_campaign_recipients(
            db, tenant_id=TENANT_ID, campaign_id=c
        ),
    }
    for name, probe in probes.items():
        counts = [
            _measure(db, lambda i=i, r=r, p=probe: p(i, r))
            for i, r in zip(ids, recipients, strict=True)
        ]
        _assert_constant(name, *counts)


def test_reads_page_with_a_keyset_and_never_write(db: Session) -> None:
    campaign, _ = _build(db, (_step(0), _step(1)), recipients=5, code="paged")
    first = list_campaign_recipients(
        db, tenant_id=TENANT_ID, campaign_id=campaign.id, limit=2
    )
    assert len(first.items) == 2 and first.next_after is not None
    seen = [item.id for item in first.items]
    cursor: PageCursor | None = first.next_after
    while cursor is not None:
        page = list_campaign_recipients(
            db, tenant_id=TENANT_ID, campaign_id=campaign.id, after=cursor, limit=2
        )
        seen.extend(item.id for item in page.items)
        cursor = page.next_after
    assert len(seen) == len(set(seen)) == 5
    assert all(item.address_hash for item in first.items)
    assert not hasattr(first.items[0], "address")

    listed = list_campaigns(
        db, tenant_id=TENANT_ID, statuses=[CampaignStatus.SCHEDULED]
    )
    assert [item.code for item in listed.items] == ["paged"]
    assert (
        list_campaigns(db, tenant_id=TENANT_ID, statuses=[CampaignStatus.DRAFT]).items
        == ()
    )
    overview = campaign_overview(db, tenant_id=TENANT_ID, campaign_id=campaign.id)
    assert overview.counters.total_recipients == 5
    assert overview.delivery_state_counts == {"pending": 5}
    with pytest.raises(CampaignError, match="between 1 and 200"):
        list_campaign_recipients(
            db, tenant_id=TENANT_ID, campaign_id=campaign.id, limit=0
        )

    # A missing counter row is computed and returned, never written.
    db.delete(
        db.scalar(
            select(CampaignCounter).where(CampaignCounter.campaign_id == campaign.id)
        )
    )
    db.flush()
    assert (
        campaign_snapshot(
            db, tenant_id=TENANT_ID, campaign_id=campaign.id
        ).counters.total_recipients
        == 5
    )
    assert db.scalar(select(func.count()).select_from(CampaignCounter)) == 0
    with pytest.raises(CampaignNotFound):
        campaign_overview(db, tenant_id=TENANT_ID, campaign_id=uuid.uuid4())
