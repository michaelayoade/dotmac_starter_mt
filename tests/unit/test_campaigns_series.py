"""Later messages of one mailing, and the reply a mailing gets: the engine and
the module's own commands on SQLite. Party's yes, the settings and the
published words are stood in. New tests, unrun."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, time, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from dotmac_approvals import ApprovalError
from dotmac_campaigns import (
    AudienceBatch,
    AudienceCandidate,
    CampaignKind,
    CreateCampaign,
    DeliveryState,
    DueWorkTrigger,
    Observation,
    ObservationKind,
    SequenceStep,
    accept_due_work,
    approval_link,
    create_campaign,
    definitions,
    ingest_audience,
    record_observation,
    repeating,
    replies,
    schedule_campaign,
    sending,
    series,
    service,
)
from dotmac_campaigns.fakes import FakeRenderer, FakeSenderResolver, FakeTimerPort
from dotmac_campaigns.models import (
    ALL_MODELS,
    Campaign,
    CampaignDeliveryIntent,
    CampaignRecipient,
)
from dotmac_kernel import channels
from dotmac_kernel.consent import (
    register_marketing_categories,
    suppression_reason,
)
from dotmac_kernel.consent_models import CommunicationSuppression
from dotmac_kernel.idempotency_models import IdempotencyRecord
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.messaging.models import OutboxEvent
from dotmac_kernel.models import Base, Tenant
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_sales import intake
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

TENANT_ID = uuid.uuid4()
MARKETING_CAMPAIGN = uuid.uuid4()
PEOPLE = ("one@example.com", "two@example.com", "three@example.com")


@pytest.fixture(autouse=True)
def stood_in(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    said: dict[str, Any] = {"yes": True, "most": 3, "days": 30}
    monkeypatch.setattr(service, "agreed_to_marketing", lambda *a: said["yes"])
    monkeypatch.setattr(series, "resolve", lambda *a, **k: said["most"])
    monkeypatch.setattr(series, "published_words", lambda *a: "1/")
    # no connection says where a WhatsApp text goes: the cases below say it
    monkeypatch.setattr(channels, "text_place", lambda *a: said.get("place", ""))
    monkeypatch.setattr(
        sending,
        "_has_break",
        stand_in(sending._has_break, lambda *a: said.get("breaks", False)),
    )
    monkeypatch.setattr(replies, "resolve", lambda *a, **k: said["days"])
    return said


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
        session.add(Tenant(id=TENANT_ID, slug="series", name="Series"))
        session.flush()
        register_marketing_categories("campaign")
        yield session
    engine.dispose()


def _now() -> datetime:
    return datetime.now(UTC)


def _draft(
    db: Session,
    *,
    channel: str = "email",
    kind: CampaignKind = CampaignKind.ONE_TIME,
    kept_days: int = 365,
    people: tuple[str, ...] = PEOPLE[:1],
) -> Campaign:
    now = _now()
    campaign = create_campaign(
        db,
        tenant_id=TENANT_ID,
        command=CreateCampaign(
            code=f"c-{uuid.uuid4().hex[:12]}",
            name="News",
            kind=kind,
            channel=channel,
            timezone="Africa/Lagos",
            scheduled_at=now + timedelta(days=1),
            send_window_start=time(0, 0),
            send_window_end=time(23, 59),
            sender_key="growth",
            steps=(SequenceStep(0, timedelta(0), "first", channel),),
            evidence_expires_at=now + timedelta(days=730),
            pii_expires_at=now + timedelta(days=kept_days),
        ),
        idempotency_key=uuid.uuid4().hex,
        idempotency_expires_at=now + timedelta(days=1),
        recorded_at=now,
    )
    ingest_audience(
        db,
        tenant_id=TENANT_ID,
        campaign_id=campaign.id,
        batch=AudienceBatch(
            "party",
            "v1",
            "a" * 64,
            "agreed",
            tuple(
                AudienceCandidate(str(uuid.uuid4()), channel, one, {}, "agreed")
                for one in people
            ),
        ),
        idempotency_key=uuid.uuid4().hex,
        idempotency_expires_at=now + timedelta(days=1),
        evaluated_at=now,
    )
    return campaign


def _add(db: Session, campaign: Campaign, days: str = "2", slug: str = "then") -> None:
    ctx = SimpleNamespace(db=db, tenant_id=TENANT_ID)
    series.add_later_message(ctx, campaign.id, {"template": slug, "days": days})


def _refused(db: Session, campaign: Campaign, days: str = "2") -> object:
    with pytest.raises(ActionRefused) as said:
        _add(db, campaign, days)
    return said.value.args[0]


def _steps(db: Session, campaign: Campaign) -> list[Any]:
    revision = service._revision(db, TENANT_ID, campaign)
    return service._steps(db, TENANT_ID, revision.id)


def test_adding_keeps_everything_and_carries_no_approved_words(db: Session) -> None:
    campaign = _draft(db)
    before = service._revision(db, TENANT_ID, campaign)
    kept = (campaign.name, campaign.scheduled_at, campaign.pii_expires_at)
    _steps(db, campaign)[0].approved_words = "old"
    _add(db, campaign)
    after = service._revision(db, TENANT_ID, campaign)
    assert after.id != before.id and after.kind == CampaignKind.NURTURE.value
    for held in (
        "channel",
        "timezone",
        "send_window_start",
        "send_window_end",
        "sender_key",
        "delivery_expires_at",
    ):
        assert getattr(after, held) == getattr(before, held), held
    assert (campaign.name, campaign.scheduled_at, campaign.pii_expires_at) == kept
    steps = _steps(db, campaign)
    assert [(s.template_slug, s.delay_seconds) for s in steps] == [
        ("first", 0),
        ("then", 172800),
    ]
    assert [s.approved_words for s in steps] == [None, None]


def test_approved_then_added_is_refused_until_approved_again(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    campaign = _draft(db)
    campaign.approval_run_id = uuid.uuid4()
    approved = {"digest": ""}
    monkeypatch.setattr(
        approval_link, "words", stand_in(approval_link.words, lambda *a: "words")
    )

    def clearance(*_a: object, content_digest: str, **_k: object) -> None:
        if content_digest != approved["digest"]:
            raise ApprovalError("another content")

    monkeypatch.setattr(
        approval_link,
        "take_clearance",
        stand_in(approval_link.take_clearance, clearance),
    )
    approved["digest"] = approval_link._digest(db, campaign)
    _add(db, campaign)
    assert approval_link._clear(db, campaign, None) == approval_link.NOT_HELD
    approved["digest"] = approval_link._digest(db, campaign)
    assert approval_link._clear(db, campaign, None) is None
    assert [s.approved_words for s in _steps(db, campaign)] == ["words", "words"]


def test_no_later_message_on_whatsapp_or_a_service_mailing(db: Session) -> None:
    assert _refused(db, _draft(db, channel="whatsapp")) == sending.NO_STOP
    service_mailing = _draft(db, kind=CampaignKind.SERVICE)
    assert _refused(db, service_mailing) == series.NOT_A_SERIES


def test_no_later_message_too_near_the_clearing_day(db: Session) -> None:
    campaign = _draft(db, kept_days=100)
    assert _refused(db, campaign, "70") == series.TOO_LATE
    assert _refused(db, campaign, "366") == series.NO_TEXT
    _add(db, campaign, "60")


def test_a_lowered_number_and_a_shorter_keeping_hold(
    db: Session, stood_in: dict[str, Any]
) -> None:
    campaign = _draft(db)
    _add(db, campaign)
    _add(db, campaign, slug="third")
    assert series.check(db, campaign, _now()) is None
    stood_in["most"] = 2
    assert series.check(db, campaign, _now()) == series.TOO_MANY
    stood_in["most"] = 3
    until = _now() + timedelta(days=20)
    assert series.check(db, campaign, _now(), until=until) == series.TOO_LATE


def test_a_repeat_waits_when_the_number_is_lowered(
    db: Session, stood_in: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    campaign = _draft(db)
    _add(db, campaign)
    campaign.status, campaign.next_run_at = "sending", _now() - timedelta(hours=1)
    db.flush()
    told: list[str] = []
    monkeypatch.setattr(
        repeating, "may_still_send", stand_in(repeating.may_still_send, lambda *a: True)
    )
    monkeypatch.setattr(repeating, "resolve", lambda *a, **k: 365)
    monkeypatch.setattr(
        sending,
        "tell_waiting",
        stand_in(sending.tell_waiting, lambda *a: told.append(str(a[-1]))),
    )
    monkeypatch.setattr(
        repeating,
        "_again",
        stand_in(repeating._again, lambda *a: pytest.fail("went again")),
    )
    stood_in["most"] = 1
    assert repeating.repeat_due(db, TENANT_ID, _now()) == 0
    assert told == [str(series.TOO_MANY)]


@pytest.mark.parametrize("started,asked", [(None, True), (_now(), False)])
def test_back_to_plan_asks_again_only_what_never_started(
    started: datetime | None, asked: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = SimpleNamespace(started_at=started)
    ctx = SimpleNamespace(
        db=SimpleNamespace(get=lambda *a: row),
        tenant_id=TENANT_ID,
        actor=SimpleNamespace(id=uuid.uuid4()),
    )
    resumed: list[bool] = []
    monkeypatch.setattr(
        definitions, "still_theirs", stand_in(definitions.still_theirs, lambda *a: None)
    )
    monkeypatch.setattr(
        definitions.approval,
        "words_stand",
        stand_in(definitions.approval.words_stand, lambda *a: True),
    )
    monkeypatch.setattr(
        definitions.mailing_link,
        "missing",
        stand_in(definitions.mailing_link.missing, lambda *a: ""),
    )
    monkeypatch.setattr(
        definitions.series,
        "check",
        stand_in(definitions.series.check, lambda *a: series.TOO_MANY),
    )
    monkeypatch.setattr(
        definitions, "_keep_sender", stand_in(definitions._keep_sender, lambda *a: None)
    )
    monkeypatch.setattr(
        definitions.service,
        "resume_campaign",
        stand_in(
            definitions.service.resume_campaign, lambda *a, **k: resumed.append(True)
        ),
    )
    if asked:
        with pytest.raises(ActionRefused):
            definitions._resume(ctx, uuid.uuid4(), "")
    else:
        definitions._resume(ctx, uuid.uuid4(), "")
    assert resumed == ([] if asked else [True])


def test_adding_asks_the_right_to_change_a_mailing() -> None:
    press = next(
        one
        for one in definitions.CAMPAIGN.kind.declared.spec.actions
        if one.code == "add_later_message"
    )
    assert press.permission == "campaigns.campaign.change"


def _send_due(db: Session, timers: FakeTimerPort, at: datetime) -> list[Any]:
    """Every current timer is accepted at ``at``, as the job would."""
    done = []
    for (_tenant, identity), held in list(timers._current.items()):
        done.append(
            accept_due_work(
                db,
                tenant_id=TENANT_ID,
                trigger=DueWorkTrigger(
                    held.timer_id,
                    identity,
                    held.generation,
                    held.due_at,
                    held.output.event_type,
                ),
                timers=timers,
                renderer=FakeRenderer(),
                senders=FakeSenderResolver(),
                idempotency_key=uuid.uuid4().hex,
                idempotency_expires_at=at + timedelta(days=30),
                accepted_at=at,
            )
        )
    return done


def _planned(db: Session, campaign: Campaign) -> FakeTimerPort:
    timers = FakeTimerPort()
    schedule_campaign(
        db,
        tenant_id=TENANT_ID,
        campaign_id=campaign.id,
        timers=timers,
        idempotency_key=uuid.uuid4().hex,
        idempotency_expires_at=_now() + timedelta(days=30),
        recorded_at=_now(),
    )
    return timers


def test_the_yes_taken_back_stops_the_second(
    db: Session, stood_in: dict[str, Any]
) -> None:
    campaign = _draft(db)
    _add(db, campaign)
    timers = _planned(db, campaign)
    first_at = _now() + timedelta(days=1, minutes=5)
    (first,) = _send_due(db, timers, first_at)
    intent = db.get(CampaignDeliveryIntent, first.delivery_intent_id)
    timers._current.clear()
    record_observation(
        db,
        tenant_id=TENANT_ID,
        observation=Observation(
            dispatch_id=intent.dispatch_id,
            kind=ObservationKind.DELIVERY,
            delivery_state=DeliveryState.ACCEPTED,
            source_owner="test",
            source_event_id="one",
            source_fingerprint="b" * 64,
            occurred_at=first_at,
        ),
        timers=timers,
        idempotency_expires_at=first_at + timedelta(days=1),
        recorded_at=first_at,
        accepted_finishes=True,
    )
    stood_in["yes"] = False
    (second,) = _send_due(db, timers, first_at + timedelta(days=3))
    assert second.delivery_intent_id is None and second.status == "suppressed"


def test_one_cleared_address_does_not_stop_the_others(db: Session) -> None:
    campaign = _draft(db, people=PEOPLE)
    timers = _planned(db, campaign)
    gone = db.scalars(
        select(CampaignRecipient).where(CampaignRecipient.campaign_id == campaign.id)
    ).first()
    gone.address = None
    db.flush()
    done = _send_due(db, timers, _now() + timedelta(days=1, minutes=5))
    assert sorted(one.delivery_intent_id is None for one in done) == [
        False,
        False,
        True,
    ]


def test_a_reply_counts_as_of_when_the_writer_last_wrote(
    db: Session, stood_in: dict[str, Any]
) -> None:
    campaign = _draft(db, channel="whatsapp", people=("+2348000000001",))
    campaign.marketing_campaign_id = MARKETING_CAMPAIGN
    timers = _planned(db, campaign)
    sent = _now() + timedelta(days=1, minutes=5)
    _send_due(db, timers, sent)

    def counted(at: datetime) -> object:
        return replies.campaign_of_reply(db, TENANT_ID, "whatsapp", "2348000000001", at)

    assert counted(sent + timedelta(hours=1)) == MARKETING_CAMPAIGN
    assert counted(sent - timedelta(hours=1)) is None, "they wrote before it"
    assert counted(sent + timedelta(days=31)) is None, "a day too old"
    stood_in["days"] = 0
    assert counted(sent + timedelta(hours=1)) is None


def test_sales_asks_with_the_moment_the_writer_last_wrote(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    wrote = _now() - timedelta(hours=1)
    asked: list[tuple[object, ...]] = []

    def campaign(_db: object, _tenant: object, *said: object) -> uuid.UUID:
        asked.append(said)
        return MARKETING_CAMPAIGN

    points = {
        intake.CHAT_CONTACT_POINT: (lambda *a: ("whatsapp", "234800", wrote),),
        intake.REPLY_CAMPAIGN_POINT: (campaign,),
    }
    monkeypatch.setattr(intake, "_asked", points.__getitem__)
    assert intake._replied_to(None, TENANT_ID, "a") == MARKETING_CAMPAIGN
    assert asked == [("whatsapp", "234800", wrote)]


@pytest.mark.parametrize(
    "place,breaks,why",
    [
        ("", False, sending.NO_STOP),
        ("whole", True, None),
        ("line", False, None),
        ("line", True, sending.NOT_ONE_LINE),
    ],
    ids=["no-place", "plain-text", "one-line", "line-breaks"],
)
def test_the_first_whatsapp_message_needs_its_way_to_stop(
    db: Session, stood_in: dict[str, Any], place: str, breaks: bool, why: object
) -> None:
    stood_in["place"], stood_in["breaks"] = place, breaks
    campaign = _draft(db, channel="whatsapp", people=("+2348000000001",))
    assert series.check(db, campaign, _now()) == why


def test_a_service_message_asks_no_stop_link(db: Session) -> None:
    campaign = _draft(db, channel="whatsapp", kind=CampaignKind.SERVICE)
    assert series.check(db, campaign, _now()) is None


def test_stop_written_back_stops_marketing_to_that_number_only(db: Session) -> None:
    at = _now()
    replies.stop_by_word(db, TENANT_ID, "whatsapp", "2348000000001", "event-1", at)
    replies.stop_by_word(db, TENANT_ID, "whatsapp", "2348000000001", "event-1", at)

    def stopped(channel: str, category: str) -> bool:
        return bool(
            suppression_reason(
                db,
                TENANT_ID,
                channel=channel,
                address="+2348000000001",
                category=category,
            )
        )

    assert stopped("whatsapp", "campaign")
    assert not stopped("whatsapp", service.SERVICE_CATEGORY)
    assert not stopped("sms", "campaign")
