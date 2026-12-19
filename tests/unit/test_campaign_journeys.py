"""Portable contracts extracted from the Sub campaign preview and stop tests."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from dotmac_campaigns import DeliveryState, RecipientStopReason, StopRecipient, journeys

REPLY = RecipientStopReason.REPLY
TRIGGER = journeys.TriggerOption(
    key="training.registered",
    label="Registration",
    capability="training.created",
    source_owner="training",
    purpose="Attendance",
    consent_reason="registration_permission",
    channels=("sms",),
    exit_rules=(journeys.ExitRule(REPLY, "responses", True),),
    required_exits=("reply",),
    max_steps=4,
)
DEFINITION = journeys.JourneyDefinition(
    code="training-course",
    name="Training",
    trigger=TRIGGER.key,
    channel="sms",
    exits=("reply",),
    steps=tuple(
        journeys.JourneyStep(
            template_slug=f"training-{i}",
            delay_seconds=i * 3600,
            advance_on="accepted" if i == 1 else "delivered",
        )
        for i in range(4)
    ),
)


@dataclass(frozen=True)
class Context:
    fact: journeys.Subject
    permitted: bool = True


@dataclass(frozen=True)
class Source:
    context: Context

    def resolve(self, *, subject_id: UUID, channel: str) -> journeys.Subject:
        return self.context.fact


@dataclass(frozen=True)
class Policy:
    context: Context

    def allows(self, subject: journeys.Subject) -> bool:
        return self.context.permitted


BINDING: journeys.Binding[Context] = journeys.Binding(TRIGGER, Source, Policy)
CATALOG = journeys.JourneyCatalog(
    (BINDING,), enabled=lambda key: key == TRIGGER.capability
)


def _fact(query: journeys.PreviewQuery) -> journeys.Subject:
    return journeys.Subject(
        query.tenant_id,
        query.subject_id,
        "sms",
        "private",
        uuid4(),
        "proof",
        True,
        uuid4(),
    )


def test_preview_rejects_cross_tenant_sources_and_cross_tenant_exits() -> None:
    query = journeys.PreviewQuery(uuid4(), uuid4(), uuid4(), 1)
    fact = _fact(query)
    foreign = replace(fact, tenant_id=uuid4())
    assert (
        CATALOG.preview(Context(foreign), definition=DEFINITION, query=query)
        is journeys.BlockReason.unresolved
    )
    enrollment, event = _exit(fact)
    assert (
        CATALOG.review_stop(
            tenant_id=foreign.tenant_id,
            definition=DEFINITION,
            event=event,
            matches=(enrollment,),
        )
        is journeys.BlockReason.unresolved
    )


def test_saved_definition_and_revision_identity() -> None:
    query = journeys.PreviewQuery(uuid4(), uuid4(), uuid4(), 1)
    ctx = Context(_fact(query))
    saved = journeys.JourneyDefinition.model_validate_json(DEFINITION.model_dump_json())
    result = CATALOG.preview(ctx, definition=saved, query=query)
    assert isinstance(result, journeys.JourneyPreview)
    assert result == CATALOG.preview(ctx, definition=DEFINITION, query=query)
    assert result.definition_fingerprint == DEFINITION.fingerprint
    assert len(result.steps) == 4
    # A saved journey selects exactly one outcome, even if the runtime
    # defaults for unconfigured follow-ups allow either outcome.
    assert [step.advance_on for step in result.steps] == [
        frozenset({DeliveryState.DELIVERED}),
        frozenset({DeliveryState.ACCEPTED}),
        frozenset({DeliveryState.DELIVERED}),
        frozenset({DeliveryState.DELIVERED}),
    ]
    assert result.steps[-1].delay == timedelta(hours=3)
    assert [step.position for step in result.steps] == list(range(4))
    assert all(step.template_channel == "sms" for step in result.steps)
    assert result.exits == TRIGGER.exit_rules
    assert "private" not in repr(result)
    assert "private" not in repr(ctx.fact)
    revised = CATALOG.preview(ctx, definition=saved, query=replace(query, revision=2))
    assert isinstance(revised, journeys.JourneyPreview)
    assert result.enrollment_key == revised.enrollment_key
    assert result.audience.source_fingerprint != revised.audience.source_fingerprint


def test_only_registered_capabilities_and_permitted_controls_are_composable() -> None:
    with pytest.raises(ValueError):
        journeys.JourneyCatalog((BINDING, BINDING), enabled=lambda _: True)
    with pytest.raises(ValueError):
        replace(TRIGGER, exit_rules=TRIGGER.exit_rules * 2)
    for update in (
        {"steps": (DEFINITION.steps[0].model_copy(update={"delay_seconds": -1}),)},
        {"trigger": "unknown"},
        {"channel": "unregistered"},
        {"exits": ()},
        {"exits": ("reply", "unknown")},
        {"steps": DEFINITION.steps * 2},
    ):
        with pytest.raises(ValueError):
            CATALOG.validate_definition(DEFINITION.model_copy(update=update))
    for update in (
        {"steps": []},
        {"consent_override": True},
        {"exits": ["reply", "reply"]},
        {"steps": [{"template_slug": "late", "delay_seconds": 1}]},
    ):
        with pytest.raises(ValueError):
            journeys.JourneyDefinition.model_validate(
                {**DEFINITION.model_dump(), **update}
            )
    disabled = journeys.JourneyCatalog((BINDING,), enabled=lambda _: False)
    query = journeys.PreviewQuery(uuid4(), uuid4(), uuid4(), 1)
    assert (
        disabled.preview(Context(_fact(query)), definition=DEFINITION, query=query)
        is journeys.BlockReason.invalid_definition
    )


def test_distinct_registered_sources_do_not_share_capabilities() -> None:
    other = replace(
        TRIGGER,
        key="club.joined",
        capability="membership.created",
        channels=("email",),
        exit_rules=(),
        required_exits=(),
        max_steps=1,
    )
    catalog = journeys.JourneyCatalog(
        (BINDING, journeys.Binding(other, Source, Policy)), enabled=lambda _: True
    )
    definition = journeys.JourneyDefinition(
        code="club-welcome",
        name="Welcome",
        trigger=other.key,
        channel="email",
        steps=(journeys.JourneyStep(template_slug="hi", delay_seconds=0),),
    )
    query = journeys.PreviewQuery(uuid4(), uuid4(), uuid4(), 1)
    context = Context(replace(_fact(query), channel="email", correlation_id=None))
    result = catalog.preview(context, definition=definition, query=query)
    assert isinstance(result, journeys.JourneyPreview)
    assert result.exits == ()
    assert len(result.steps) == 1
    assert result.steps[0].template_channel == "email"
    assert result.enrollment_key != DEFINITION.enrollment_key(
        query.tenant_id, query.subject_id
    )
    with pytest.raises(ValueError):
        catalog.validate_definition(definition.model_copy(update={"exits": ("reply",)}))


def test_no_consent_or_unresolved_identity_cannot_be_overridden() -> None:
    query = journeys.PreviewQuery(uuid4(), uuid4(), uuid4(), 1)
    fact = _fact(query)
    for mismatch in (
        replace(fact, subject_id=uuid4()),
        replace(fact, channel="other"),
        replace(fact, address="  "),
        replace(fact, evidence_fingerprint=""),
    ):
        assert (
            CATALOG.preview(Context(mismatch), definition=DEFINITION, query=query)
            is journeys.BlockReason.unresolved
        )
    assert (
        CATALOG.preview(
            Context(replace(fact, consented=False)), definition=DEFINITION, query=query
        )
        is journeys.BlockReason.no_consent
    )
    assert (
        CATALOG.preview(Context(fact, False), definition=DEFINITION, query=query)
        is journeys.BlockReason.suppressed
    )


def _exit(fact: journeys.Subject) -> tuple[journeys.Enrollment, journeys.StopEvent]:
    return (
        journeys.Enrollment(
            fact.tenant_id,
            fact.subject_id,
            DEFINITION.enrollment_key(fact.tenant_id, fact.subject_id),
            fact.correlation_id,
            uuid4(),
            DEFINITION.fingerprint,
        ),
        journeys.StopEvent(
            fact.tenant_id,
            fact.subject_id,
            uuid4(),
            datetime.now(UTC),
            REPLY,
            "responses",
            fact.correlation_id,
        ),
    )


def test_exit_requires_one_matching_recipient_and_the_registered_event_owner() -> None:
    query = journeys.PreviewQuery(uuid4(), uuid4(), uuid4(), 1)
    enrollment, event = _exit(_fact(query))

    def review(
        observation: journeys.StopEvent, *matches: journeys.Enrollment
    ) -> StopRecipient | journeys.BlockReason:
        return CATALOG.review_stop(
            tenant_id=query.tenant_id,
            definition=DEFINITION,
            event=observation,
            matches=matches,
        )

    stop = review(event, enrollment)
    assert isinstance(stop, StopRecipient)
    assert stop.recipient_id == enrollment.recipient_id
    assert stop.source_event_id == str(event.event_id)
    for mismatch in (
        replace(event, subject_id=uuid4()),
        replace(event, tenant_id=uuid4()),
        replace(event, correlation_id=None),
        replace(event, correlation_id=uuid4()),
        replace(event, source_owner="other"),
        replace(event, reason=RecipientStopReason.QUOTE_REQUEST),
        replace(event, occurred_at=event.occurred_at.replace(tzinfo=None)),
    ):
        assert review(mismatch, enrollment) is journeys.BlockReason.unresolved
    for matches in (
        (),
        (enrollment, enrollment),
        (replace(enrollment, definition_fingerprint="stale"),),
        (replace(enrollment, enrollment_key=uuid4()),),
    ):
        assert review(event, *matches) is journeys.BlockReason.unresolved
