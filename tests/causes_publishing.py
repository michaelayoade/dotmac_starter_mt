"""The causes of a publication's steps: its time has come, its text was taken
back, the channel answers, or a person looked and says what is there. What a
source keeps and what a channel says are answered here."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

from dotmac_kernel.audit_record import job_run
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.jobs import JobOutcome
from dotmac_kernel.lists import ListContext
from dotmac_kernel.testing.kind_conformance import World, press
from dotmac_publishing import page, service, waiting
from dotmac_publishing.contracts import (
    DeliveryObservationV1,
    DeliveryOutcome,
    PublicationSnapshotV1,
    PublicationTarget,
    PublicationTimerTrigger,
    RequestPublication,
)
from dotmac_publishing.models import PublicationRelease

from tests.causes_kit import Recipe


def _asked_for(ctx: ListContext, targets: int = 1) -> PublicationRelease:
    """Wanted three days ago, so it is due, and late once handed over."""
    now = datetime.now(UTC)
    return service.request_publication(
        ctx.db,
        scope=TenantScope(ctx.tenant_id),
        command=RequestPublication(
            request_key=f"kit-{uuid.uuid4().hex}",
            requested_for=now - timedelta(days=3),
            snapshot=PublicationSnapshotV1(
                source_ref=f"kit:{uuid.uuid4().hex}",
                title="Kit",
                body="Kit",
                variant_key=None,
                creative_refs=(),
            ),
            targets=tuple(PublicationTarget(f"kit-{n}") for n in range(targets)),
        ),
        timers=page._ByRow(),
        recorded_at=now,
    )


def _due_job(world: World, taken_back: bool) -> str:
    """The job's own run. Whether the text still stands is its source's
    answer."""
    with world.context(world.organisation, frozenset()) as ctx:
        row = _asked_for(ctx)
        mine = row.source_ref
        source = SimpleNamespace(still=lambda db, t, ref: not taken_back or ref != mine)
        held = page.partners
        with (
            patch.object(
                page,
                "partners",
                lambda point: (
                    [source] if point == page.SOURCES_POINT else held(point)
                ),
            ),
            job_run("publishing.send_due"),
        ):
            page.send_job(ctx.db, TenantScope(ctx.tenant_id), JobOutcome())
        ctx.db.flush()
        return str(row.id)


def _handed_over(ctx: ListContext, targets: int = 1) -> PublicationRelease:
    row = _asked_for(ctx, targets)
    return service.dispatch_due_publication(
        ctx.db,
        scope=TenantScope(ctx.tenant_id),
        trigger=PublicationTimerTrigger(
            row.id, row.id, row.timer_generation or 1, row.requested_for
        ),
        timers=page._ByRow(),
        recorded_at=datetime.now(UTC),
    )


def _channel_says(
    ctx: ListContext, row: PublicationRelease, position: int, said: DeliveryOutcome
) -> None:
    """The channel's answer about one delivery."""
    delivery = sorted(row.deliveries, key=lambda one: one.target_order)[position]
    found = waiting.latest(ctx.db, ctx.tenant_id, delivery.id)
    assert found is not None
    now = datetime.now(UTC)
    service.record_delivery_observation(
        ctx.db,
        scope=TenantScope(ctx.tenant_id),
        command=DeliveryObservationV1(
            receipt_ref=f"kit:{found.id}",
            attempt_ref=str(found.id),
            outcome=said,
            observed_at=now,
            remote_ref="kit" if said == DeliveryOutcome.PUBLISHED else None,
            error_detail="kit" if said == DeliveryOutcome.FAILED else None,
        ),
        recorded_at=now,
    )


def _answered(*said: DeliveryOutcome) -> Callable[[World], str]:
    """One target for each answer, in turn."""

    def make(world: World) -> str:
        with world.context(world.organisation, frozenset()) as ctx:
            row = _handed_over(ctx, len(said))
            for position, outcome in enumerate(said):
                _channel_says(ctx, row, position, outcome)
            return str(row.id)

    return make


def _checked(action: str, published_first: bool = False) -> Callable[[World], str]:
    """A person presses what they found at the channel, on what is unanswered;
    ``published_first``: a first target the channel had already confirmed."""

    def make(world: World) -> str:
        with world.context(world.organisation, frozenset()) as ctx:
            row = _handed_over(ctx, 2 if published_first else 1)
            if published_first:
                _channel_says(ctx, row, 0, DeliveryOutcome.PUBLISHED)
            person = replace(ctx, actor=SimpleNamespace(id=uuid.UUID(ctx.actor_id)))
            press(person, "publication_release", action, str(row.id))
            return str(row.id)

    return make


_PUBLISHED, _FAILED = DeliveryOutcome.PUBLISHED, DeliveryOutcome.FAILED
_GONE = DeliveryOutcome.CANCELLED

RECIPES: tuple[Recipe, ...] = (
    (
        "publication_release",
        "cancel",
        "source_taken_back",
        lambda world: _due_job(world, taken_back=True),
    ),
    (
        "publication_release",
        "hand_over",
        "time_come",
        lambda world: _due_job(world, taken_back=False),
    ),
    ("publication_release", "went_out", "channel_answered", _answered(_PUBLISHED)),
    (
        "publication_release",
        "partly",
        "channel_answered",
        _answered(_PUBLISHED, _FAILED),
    ),
    ("publication_release", "not_out", "channel_answered", _answered(_FAILED)),
    ("publication_release", "cancelled_there", "channel_answered", _answered(_GONE)),
    ("publication_release", "went_out", "person_checked", _checked("was_published")),
    (
        "publication_release",
        "partly",
        "person_checked",
        _checked("was_not", published_first=True),
    ),
    ("publication_release", "not_out", "person_checked", _checked("was_not")),
)
