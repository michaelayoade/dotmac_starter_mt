"""Publications on screen, "Publish", and the job that hands them over.

What can be published, and where to, are told by the modules that keep them
(``publishing.sources`` and ``publishing.targets``); with nobody to tell, there
is nothing to choose and nothing is published. The release keeps its own copy of
the words, taken when "Publish" is pressed. One that was handed over and never
answered is never sent again by itself: a person looks at the channel and says.
"""

from __future__ import annotations

import sys
import uuid
from collections.abc import Mapping
from datetime import UTC, date, datetime, time
from typing import Any, Final
from uuid import UUID

from dotmac_kernel import record_actions
from dotmac_kernel.action_preview import Worked, confirm_worked
from dotmac_kernel.audit_record import service_acting
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.commands import DONE, Answer
from dotmac_kernel.display import company_day, company_zone
from dotmac_kernel.doctype_resource import resource
from dotmac_kernel.lists import ActionField, ActionRefused, ListContext
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.record_actions import actions_of
from dotmac_kernel.record_kind import action as record_action
from dotmac_kernel.records import EntriesSection, Entry
from dotmac_kernel.viewer_rights import rights_where_installed
from dotmac_kernel.web_surfaces import LocalizedText as T
from sqlalchemy import func, select

from dotmac_publishing import service
from dotmac_publishing.contracts import (
    DeliveryObservationV1,
    DeliveryOutcome,
    PublicationSnapshotV1,
    PublicationTarget,
    PublicationTimerTrigger,
    PublishingError,
    RequestPublication,
    ScheduledPublicationTimer,
    TimerAcceptance,
    TimerCancellation,
)
from dotmac_publishing.lifecycle import DeliveryState, PublicationState
from dotmac_publishing.models import PublicationDelivery, PublicationRelease
from dotmac_publishing.waiting import (
    TARGETS_POINT,
    latest,
    partners,
    tell,
    unanswered,
)

__all__ = ["RELEASE", "SOURCES_POINT", "TARGETS_POINT", "send_job", "wire"]

#: ``Partner(code, source)``: ``source.right`` is the right to change what it
#: keeps; ``source.offered(db, tenant_id)`` gives ``(ref, label)`` of what may be
#: published now, and ``source.snapshot(db, tenant_id, ref)`` its words as
#: ``source_ref``, ``title``, ``body``, ``variant_key`` (and ``files``: how many
#: files it has), or None; ``source.still(db, tenant_id, source_ref)`` is False
#: once what is its own was taken back.
SOURCES_POINT: Final = "publishing.sources"
CHANGE: Final = "publishing.release.change"

_NOT_THERE: Final = T("publishing.not_there", "This is not there any more")
_NOT_READY: Final = T("publishing.not_ready", "It is not approved and ready")
_NOWHERE: Final = T("publishing.nowhere", "That connection can't publish now")
_WHEN: Final = T("publishing.when", "Check the time: HH:MM")
_NOT_NOW: Final = T("publishing.not_now", "This is not possible now")
_NOT_YOURS: Final = T("publishing.not_yours", "You may not change that post")
_WAIT: Final = T(
    "publishing.wait",
    "It is still on its way; a person settles it once nothing answers",
)
_HAS_FILES: Final = T(
    "publishing.has_files",
    "The post has files, and files can't be sent yet: take them off first",
)
_ALREADY: Final = T("publishing.already", "This text already goes there")
_GOING: Final = T("publishing.going", "The connection already has it")
#: The delivery states a text has at a connection, what is still to come first.
_THERE: Final = {
    DeliveryState.PENDING: 0,
    DeliveryState.INTENT_PUBLISHED: 1,
    DeliveryState.ACCEPTED: 1,
    DeliveryState.PUBLISHED: 2,
}


class _ByRow:
    """The release is its own timer: the job takes it when its time has come."""

    def schedule(
        self,
        db: Any,
        *,
        tenant_id: UUID,
        publication_release_id: UUID,
        due_at: datetime,
        recorded_at: datetime,
    ) -> ScheduledPublicationTimer:
        return ScheduledPublicationTimer(
            publication_release_id, publication_release_id, 1, due_at
        )

    def accept(
        self,
        db: Any,
        *,
        tenant_id: UUID,
        trigger: PublicationTimerTrigger,
        accepted_at: datetime,
    ) -> TimerAcceptance:
        return TimerAcceptance(True)

    def cancel(
        self,
        db: Any,
        *,
        tenant_id: UUID,
        publication_release_id: UUID,
        recorded_at: datetime,
    ) -> TimerCancellation:
        return TimerCancellation(True)


def _offered(point: str) -> Any:
    def options(ctx: ListContext) -> list[tuple[str, str]]:
        return [
            one
            for partner in partners(point)
            # a source's texts are shown only to who may change them
            if not (right := getattr(partner, "right", "")) or ctx.can(right)
            for one in partner.offered(ctx.db, ctx.tenant_id)
        ]

    return options


def _chosen(
    ctx: ListContext, values: Mapping[str, Any]
) -> tuple[PublicationSnapshotV1, str, str, datetime | None]:
    """The words, the connection and its name, and the time (None: now)."""
    source_ref = str(values.get("source") or "")
    found = None
    for partner in partners(SOURCES_POINT):
        said = partner.snapshot(ctx.db, ctx.tenant_id, source_ref)
        if said is not None:
            if not ctx.can(partner.right):
                raise ActionRefused(_NOT_YOURS)
            said = dict(said)
            if said.pop("files", 0):
                raise ActionRefused(_HAS_FILES)
            found = PublicationSnapshotV1(creative_refs=(), **said)
            break
    if found is None:
        raise ActionRefused(_NOT_READY)
    target_ref = str(values.get("target") or "")
    names = dict(_offered(TARGETS_POINT)(ctx))
    if target_ref not in names:
        raise ActionRefused(_NOWHERE)
    on = values.get("send_day")
    if not on:
        return found, target_ref, names[target_ref], None
    try:
        day = on if isinstance(on, date) else date.fromisoformat(str(on))
        clock = time.fromisoformat(str(values.get("send_clock") or "09:00"))
    except ValueError:
        raise ActionRefused(_WHEN) from None
    zone = company_zone(ctx.db, ctx.tenant_id)
    return found, target_ref, names[target_ref], datetime.combine(day, clock, zone)


def _earlier(ctx: ListContext, source_ref: str, target_ref: str) -> str:
    """What this text's source already has at that connection: planned there, on
    its way without an answer yet, or the day it was published; else ""."""
    rows = ctx.db.execute(
        select(
            PublicationDelivery.state,
            PublicationDelivery.updated_at,
            PublicationRelease.requested_for,
        )
        .join(PublicationRelease)
        .where(
            PublicationDelivery.tenant_id == ctx.tenant_id,
            PublicationDelivery.target_ref == target_ref,
            PublicationDelivery.state.in_(tuple(_THERE)),
            PublicationRelease.source_ref == source_ref,
        )
        .order_by(PublicationDelivery.updated_at.desc())
    ).all()
    if not rows:
        return ""
    # what is still to come matters before what is already out
    state, when, asked_for = min(rows, key=lambda row: _THERE[row[0]])
    if state == DeliveryState.PENDING:
        return f"already planned there for {asked_for.date().isoformat()}"
    if state == DeliveryState.PUBLISHED:
        day = company_day(ctx.db, ctx.tenant_id, when)
        return f"already published there on {day.isoformat()}"
    return "already on its way there, without an answer yet"


def _shown(ctx: ListContext, record_id: Any, values: Mapping[str, Any]) -> Worked:
    """What would go, where and when, before it does."""
    found, target_ref, name, when = _chosen(ctx, values)
    if said := _earlier(ctx, found.source_ref, target_ref):
        name = f"{name} ({said})"
    return Worked(
        columns=("Where", "When", "Title", "Text"),
        rows=((name, when.isoformat() if when else "now", found.title, found.body),),
    )


def _publish(ctx: ListContext, values: Mapping[str, Any]) -> str:
    # "ready" publishes nothing: a person with the right presses
    if not ctx.can(CHANGE) or service_acting(ctx.db) is not None:
        raise ActionRefused(_NOT_NOW)
    found, target_ref, _, when = _chosen(ctx, values)
    confirm_worked()
    now = datetime.now(UTC)
    asked_for = when.isoformat() if when else "now"
    # after a cancellation the same text may be asked for again, at that
    # connection only
    cancelled = ctx.db.scalar(
        select(func.count())
        .select_from(PublicationRelease)
        .join(PublicationDelivery)
        .where(
            PublicationRelease.tenant_id == ctx.tenant_id,
            PublicationRelease.source_ref == found.source_ref,
            PublicationRelease.state == PublicationState.CANCELLED,
            PublicationDelivery.target_ref == target_ref,
        )
    )
    request_key = str(
        uuid.uuid5(
            ctx.tenant_id,
            f"{found.source_ref}|{target_ref}|{found.digest}|{asked_for}|{cancelled}",
        )
    )
    if ctx.db.scalar(
        select(PublicationRelease.id).where(
            PublicationRelease.tenant_id == ctx.tenant_id,
            PublicationRelease.request_key == request_key,
        )
    ):
        raise ActionRefused(_ALREADY)
    release = service.request_publication(
        ctx.db,
        scope=TenantScope(ctx.tenant_id),
        command=RequestPublication(
            # the same words to the same place at the same time are one
            request_key=request_key,
            requested_for=when or now,
            snapshot=found,
            targets=(PublicationTarget(target_ref),),
            actor_ref=str(ctx.actor.id),
        ),
        timers=_ByRow(),
        recorded_at=now,
    )
    return str(release.id)


def _held(ctx: ListContext, record_id: UUID) -> PublicationRelease:
    row = ctx.db.get(PublicationRelease, record_id)
    if row is None or row.tenant_id != ctx.tenant_id or not ctx.can(CHANGE):
        raise ActionRefused(_NOT_THERE)
    return row


def _done(ctx: ListContext, row: PublicationRelease) -> Answer:
    return Answer(DONE, row.id, ctx.actor_id, datetime.now(UTC), str(row.state.value))


def _cancel(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: Any,
    reason: str = "",
    day: Any = None,
    values: Mapping[str, Any] | None = None,
) -> Answer:
    row = _held(ctx, record_id)
    scope = TenantScope(ctx.tenant_id)
    if row.state == PublicationState.DISPATCHING:
        # held first, as the hand-over holds it
        row = service._release(ctx.db, ctx.tenant_id, row.id, lock=True)
        for delivery in row.deliveries:
            if delivery.state == DeliveryState.ACCEPTED:
                raise ActionRefused(_GOING)
            if delivery.state != DeliveryState.INTENT_PUBLISHED:
                continue
            attempt = latest(ctx.db, ctx.tenant_id, delivery.id)
            for partner in partners(TARGETS_POINT):
                if attempt is not None and not partner.take_back(
                    ctx.db, ctx.tenant_id, attempt.id, ctx.actor.id
                ):
                    raise ActionRefused(_GOING)
        return _done(
            ctx,
            service.cancel_unsent(ctx.db, scope=scope, publication_release_id=row.id),
        )
    try:
        row = service.cancel_publication(
            ctx.db,
            scope=scope,
            publication_release_id=row.id,
            timers=_ByRow(),
            recorded_at=datetime.now(UTC),
        )
    except PublishingError:
        raise ActionRefused(_NOT_NOW) from None
    return _done(ctx, row)


def _retry(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: Any,
    reason: str = "",
    day: Any = None,
    values: Mapping[str, Any] | None = None,
) -> Answer:
    """Only what failed."""
    row = _held(ctx, record_id)
    failed = [one.id for one in row.deliveries if one.state == DeliveryState.FAILED]
    if not failed:
        raise ActionRefused(_NOT_NOW)
    for delivery_id in failed:
        old = latest(ctx.db, ctx.tenant_id, delivery_id)
        for partner in partners(TARGETS_POINT):
            # the old send is closed, so it can't also leave from there
            if old is not None and not partner.close(
                ctx.db, ctx.tenant_id, old.id, False, ctx.actor.id
            ):
                raise ActionRefused(_GOING)
        service.retry_delivery(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            publication_delivery_id=delivery_id,
            request_key=f"page:{delivery_id}:{key}"[:200],
            recorded_at=datetime.now(UTC),
        )
    return _done(ctx, row)


def _settle(outcome: DeliveryOutcome) -> Any:
    def run(
        ctx: ListContext,
        record_id: UUID,
        *,
        key: Any,
        reason: str = "",
        day: Any = None,
        values: Mapping[str, Any] | None = None,
    ) -> Answer:
        """A person looked at the channel and says what is there."""
        row = _held(ctx, record_id)
        open_ones = unanswered(ctx.db, ctx.tenant_id, row)
        if not open_ones:
            raise ActionRefused(_WAIT)
        now = datetime.now(UTC)
        for attempt in open_ones:
            service.record_delivery_observation(
                ctx.db,
                scope=TenantScope(ctx.tenant_id),
                command=DeliveryObservationV1(
                    receipt_ref=f"person:{attempt}",
                    attempt_ref=str(attempt),
                    outcome=outcome,
                    observed_at=now,
                    remote_ref=(
                        str((values or {}).get("post_address") or "").strip() or None
                    ),
                    error_detail=(
                        f"checked by {ctx.actor_id}"
                        if outcome == DeliveryOutcome.FAILED
                        else None
                    ),
                ),
                recorded_at=now,
                cause="person_checked",
            )
            # closed where it was sent from, so it can't be sent again there
            for partner in partners(TARGETS_POINT):
                if not partner.close(
                    ctx.db,
                    ctx.tenant_id,
                    attempt,
                    outcome == DeliveryOutcome.PUBLISHED,
                    ctx.actor.id,
                ):
                    raise ActionRefused(_GOING)
        return _done(ctx, row)

    return run


def wire(module: ModuleManifest) -> None:
    actions_of(PublicationRelease, module=module)
    # inside=True: these two write the status in their own press's command
    for code, run in (("cancel", _cancel), ("retry", _retry)):
        record_actions.carried_by(
            PublicationRelease, code, run, moves_value=False, inside=True
        )
    for code, run in (
        ("was_published", _settle(DeliveryOutcome.PUBLISHED)),
        ("was_not", _settle(DeliveryOutcome.FAILED)),
    ):
        record_actions.carried_by(PublicationRelease, code, run, moves_value=False)


def _deliveries(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> list[Entry]:
    row = ctx.db.get(PublicationRelease, UUID(record_id))
    if row is None or row.tenant_id != ctx.tenant_id:
        return []
    names = dict(_offered(TARGETS_POINT)(ctx))
    entries = []
    for one in row.deliveries:
        said = one.state.value
        if said == DeliveryState.INTENT_PUBLISHED.value:
            said = "handed over, no answer yet"
        entries.append(
            Entry(
                id=str(one.id),
                when=one.updated_at,
                who="",
                text=f"{names.get(one.target_ref, one.target_ref)}"
                + (f" ({one.error_detail})" if one.error_detail else ""),
                badge=said,
            )
        )
    return entries[offset : offset + limit]


def send_job(db: Any, scope: Any, run_context: Any) -> Any:
    """Hand over what is due. Nothing is called out to here: a command goes to
    the outbox, and whoever carries it answers later."""
    now = datetime.now(UTC)
    due = db.scalars(
        select(PublicationRelease.id)
        .where(
            PublicationRelease.tenant_id == scope.tenant_id,
            PublicationRelease.state == PublicationState.SCHEDULED,
            PublicationRelease.requested_for <= now,
        )
        .order_by(PublicationRelease.requested_for)
        .limit(50)
    ).all()
    sent = 0
    tell(db, scope.tenant_id, now)
    for release_id in due:
        try:
            with db.begin_nested():
                # holds the row and reads it again
                release = service._release(db, scope.tenant_id, release_id, lock=True)
                if release.state != PublicationState.SCHEDULED:
                    continue
                if not all(
                    one.still(db, scope.tenant_id, release.source_ref)
                    for one in partners(SOURCES_POINT)
                ):
                    service.cancel_publication(
                        db,
                        scope=TenantScope(scope.tenant_id),
                        publication_release_id=release.id,
                        timers=_ByRow(),
                        recorded_at=now,
                        cause="source_taken_back",
                    )
                    continue
                service.dispatch_due_publication(
                    db,
                    scope=TenantScope(scope.tenant_id),
                    trigger=PublicationTimerTrigger(
                        release.id,
                        release.id,
                        release.timer_generation or 1,
                        release.requested_for,
                    ),
                    timers=_ByRow(),
                    recorded_at=now,
                )
            sent += 1
        except PublishingError:
            continue
    runner = sys.modules[type(run_context).__module__]
    return runner.JobOutcome(detail="published", counters={"rows": sent})


RELEASE: Final = resource(
    PublicationRelease,
    asks_rights=rights_where_installed("content.post.change"),
    refusals=(_NOT_THERE, _NOT_NOW, _WAIT, _GOING),
    sections=(
        EntriesSection(
            "deliveries",
            T(
                "publishing.deliveries",
                "Where it goes (a published post is taken away at the channel)",
            ),
            _deliveries,
            read="publishing.release.read",
        ),
    ),
    actions=(
        record_action(
            "publish",
            T("publishing.publish", "Publish a post"),
            CHANGE,
            _publish,
            on="list",
            works_out=_shown,
            ask=(
                ActionField(
                    "source",
                    T("publishing.ask.source", "Approved text"),
                    "select",
                    required=True,
                    options=_offered(SOURCES_POINT),
                ),
                ActionField(
                    "target",
                    T("publishing.ask.target", "Connection"),
                    "select",
                    required=True,
                    options=_offered(TARGETS_POINT),
                ),
                ActionField(
                    "send_day", T("publishing.ask.day", "On (empty: now)"), "date"
                ),
                ActionField("send_clock", T("publishing.ask.clock", "At (HH:MM)")),
            ),
            refusals=(
                _NOT_READY,
                _NOWHERE,
                _WHEN,
                _NOT_YOURS,
                _NOT_NOW,
                _HAS_FILES,
                _ALREADY,
            ),
        ),
    ),
)
