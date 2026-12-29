"""A post to publication: written, planned on the calendar, made ready,
published on a connection, and the answer heard.

The connection is a stand-in: no connector publishes yet, and nothing is called.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest
from dotmac_content import publishing_link
from dotmac_content.models import ContentItem
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.testing.commands import planted
from dotmac_kernel.testing.kind_conformance import World
from dotmac_publishing import page, service, waiting
from dotmac_publishing.contracts import DeliveryObservationV1, DeliveryOutcome
from dotmac_publishing.models import PublicationAttempt, PublicationRelease
from sqlalchemy import select

from tests.scenarios.journey import Held, carry_out, make
from tests.scenarios.people import Cast

_EDITOR = frozenset(
    {
        "content.post.read",
        "content.post.change",
        "publishing.release.read",
        "publishing.release.change",
    }
)
_PAGE = "made-up-page"


class JobOutcome:
    """What the job hands its runner; this module stands in for the runner."""

    def __init__(self, **said: Any) -> None:
        self.said = said


class _Run:
    pass


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    try:
        yield made
    finally:
        made.close()


class _Connection:
    """A connection's side, standing in: what it was asked to close."""

    def __init__(self) -> None:
        self.silent = False
        self.closed: list[bool] = []
        self.taken_back = 0

    def offered(self, db: Any, tenant: UUID) -> list[tuple[str, str]]:
        return [(_PAGE, "Made-up page")]

    def waits_for_person(self, db: Any, tenant: UUID, attempt: UUID) -> bool:
        return self.silent

    def going(self, db: Any, tenant: UUID, attempt: UUID) -> bool:
        return False

    def close(
        self, db: Any, tenant: UUID, attempt: UUID, published: bool, actor: UUID
    ) -> bool:
        self.closed.append(published)
        return True

    def take_back(
        self, db: Any, tenant: UUID, attempt: UUID, actor: UUID | None = None
    ) -> bool:
        self.taken_back += 1
        return True


@contextmanager
def _sides(connection: _Connection) -> Iterator[None]:
    source = SimpleNamespace(
        right="content.post.change",
        offered=publishing_link.offered,
        snapshot=publishing_link.snapshot,
        still=publishing_link.still,
    )

    def partners(point: str) -> list[Any]:
        return [source] if point == page.SOURCES_POINT else [connection]

    with planted(page, "partners", partners), planted(waiting, "partners", partners):
        yield


def _handed_over(cast: Cast, held: Held, on: date | None = None) -> UUID:
    """A post made ready, "Publish" pressed, and the job's hand-over."""
    with cast.staff("editor", _EDITOR) as ctx:
        make(
            ctx,
            held,
            f"walk:{held.run}:post",
            "post",
            "post",
            given={
                "title": f"Made-up news {held.run[:8]}",
                "body": "Made-up words",
            },
        )
        post = UUID(held.ids["post"])
        day = (ctx.now + timedelta(days=2)).isoformat()
        carry_out(
            ctx,
            ContentItem,
            "plan",
            post,
            key=f"{held.run}:plan",
            values={"planned_for": day},
        )
        carry_out(ctx, ContentItem, "ready", post, key=f"{held.run}:ready")
    with cast.staff("editor", _EDITOR) as ctx:
        asked = {"source": str(post), "target": _PAGE, "send_day": on}
        release = UUID(page._publish(ctx, asked))
    with cast.staff("job", frozenset()) as ctx:
        page.send_job(ctx.db, TenantScope(ctx.tenant_id), _Run())
    return release


def _state(cast: Cast, release: UUID) -> str:
    with cast.staff("editor", _EDITOR) as ctx:
        return ctx.db.get(PublicationRelease, release).state.value


@pytest.mark.parametrize(
    ("outcome", "ends"),
    [(DeliveryOutcome.PUBLISHED, "published"), (DeliveryOutcome.FAILED, "failed")],
)
def test_a_person_settles_a_send_nothing_answered(
    cast: Cast, outcome: DeliveryOutcome, ends: str
) -> None:
    connection = _Connection()
    with _sides(connection):
        release = _handed_over(cast, Held())
        connection.silent = True
        with cast.staff("editor", _EDITOR) as ctx:
            page._settle(outcome)(
                ctx, release, key="settle", values={"post_address": "made-up-1"}
            )
    assert _state(cast, release) == ends
    assert connection.closed == [outcome == DeliveryOutcome.PUBLISHED]


def test_trying_again_closes_the_old_send(cast: Cast) -> None:
    connection = _Connection()
    with _sides(connection):
        release = _handed_over(cast, Held())
        connection.silent = True
        with cast.staff("editor", _EDITOR) as ctx:
            page._settle(DeliveryOutcome.FAILED)(ctx, release, key="settle")
        with cast.staff("editor", _EDITOR) as ctx:
            page._retry(ctx, release, key="again")
    assert _state(cast, release) == "dispatching"
    assert connection.closed == [False, False]


def test_what_the_connection_has_not_had_is_cancelled(cast: Cast) -> None:
    connection = _Connection()
    with _sides(connection):
        release = _handed_over(cast, Held())
        with cast.staff("editor", _EDITOR) as ctx:
            page._cancel(ctx, release, key="cancel")
    assert _state(cast, release) == "cancelled"
    assert connection.taken_back == 1


@pytest.mark.journey("P3", part=True)
def test_a_post_is_written_planned_and_published(cast: Cast) -> None:
    held = Held()
    title = f"Made-up news {held.run[:8]}"
    with cast.staff("editor", _EDITOR) as ctx:
        make(
            ctx,
            held,
            f"walk:{held.run}:post",
            "post",
            "post",
            given={
                "title": title,
                "body": "Made-up words",
            },
        )
        post = UUID(held.ids["post"])
        carry_out(ctx, ContentItem, "ready", post, key=f"{held.run}:ready")

    with _sides(_Connection()):
        with cast.staff("editor", _EDITOR) as ctx:
            release = UUID(page._publish(ctx, {"source": str(post), "target": _PAGE}))
        with cast.staff("job", frozenset()) as ctx:
            page.send_job(ctx.db, TenantScope(ctx.tenant_id), _Run())

    with cast.staff("editor", _EDITOR) as ctx:
        attempt = ctx.db.scalars(
            select(PublicationAttempt.id)
            .where(
                PublicationAttempt.tenant_id == ctx.tenant_id,
                PublicationAttempt.outbox_event_ref != "",
            )
            .order_by(PublicationAttempt.requested_at.desc())
        ).first()
        now = datetime.now(UTC)
        service.record_delivery_observation(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            command=DeliveryObservationV1(
                receipt_ref=f"walk:{held.run}",
                attempt_ref=str(attempt),
                outcome=DeliveryOutcome.PUBLISHED,
                observed_at=now,
                remote_ref="made-up-1",
                error_detail=None,
            ),
            recorded_at=now,
        )
        row = ctx.db.get(PublicationRelease, release)
        assert (row.title, row.state.value) == (title, "published")


def test_a_late_post_goes_to_a_person(cast: Cast) -> None:
    connection = _Connection()
    with _sides(connection):
        release = _handed_over(cast, Held(), on=date.today() - timedelta(days=3))
        with cast.staff("job", frozenset()) as ctx:
            page.send_job(ctx.db, TenantScope(ctx.tenant_id), _Run())
        assert connection.taken_back >= 1
        with cast.staff("editor", _EDITOR) as ctx:
            page._settle(DeliveryOutcome.FAILED)(ctx, release, key="late")
    assert _state(cast, release) == "failed"


def test_a_post_with_files_is_refused(cast: Cast) -> None:
    road = SimpleNamespace(count=lambda *a: 1)
    with (
        planted(publishing_link, "record_files_road", lambda: road),
        _sides(_Connection()),
        pytest.raises(ActionRefused, match="files"),
    ):
        _handed_over(cast, Held())
