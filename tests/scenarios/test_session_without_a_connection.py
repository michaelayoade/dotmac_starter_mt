"""A running session kept before the server connection was. A report of a named
server is its own only by the same login and the same start; nothing is written
on the old row, so its use is counted once. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from dotmac_kernel.testing.kind_conformance import World
from dotmac_network_access.contracts import RecordAccounting
from dotmac_network_access.models import AccessSession
from dotmac_network_access.service import record_accounting
from dotmac_usage.models import UsageDay
from sqlalchemy import func, select

from tests.scenarios.internet_service import internet_service, login_of
from tests.scenarios.journey import Held
from tests.scenarios.people import Cast


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _say(
    cast: Cast,
    server: str,
    number: str,
    login: str,
    via: str | None,
    at: datetime,
    *,
    began: datetime,
    octets: int,
    kind: str = "interim",
) -> None:
    said = str(uuid4())
    with cast.staff("collector", frozenset()) as ctx:
        record_accounting(
            ctx.db,
            tenant_id=ctx.tenant_id,
            command=RecordAccounting(
                subject_ref=login,
                nas_ref=server,
                session_ref=number,
                event_kind=kind,
                input_octets=octets,
                output_octets=0,
                session_seconds=int((at - began).total_seconds()),
                source_ref=said,
                observed_at=at,
                fingerprint=said,
                connection_ref=via,
                started_at=began,
            ),
        )


def _of(cast: Cast, server: str, number: str) -> list[tuple[str | None, str, str]]:
    with cast.staff("collector", frozenset()) as ctx:
        rows = ctx.db.scalars(
            select(AccessSession).where(
                AccessSession.nas_ref == server,
                AccessSession.session_ref == number,
            )
        )
        return sorted(
            ((row.connection_ref, row.subject_ref, row.state) for row in rows),
            key=str,
        )


def test_an_old_session_is_matched_only_by_login_and_start(cast: Cast) -> None:
    server = f"nas-{uuid4().hex[:8]}"
    home, other = f"home-{server}", f"other-{server}"
    now = datetime.now(UTC)
    began = now - timedelta(minutes=10)
    later = now + timedelta(seconds=60)

    # the same login and start: one session, still without a connection
    _say(cast, server, "0001", home, None, now, began=began, octets=10)
    _say(cast, server, "0001", home, "one", later, began=began, octets=20)
    assert _of(cast, server, "0001") == [(None, home, "active")]
    # stopped; a late report after the stop opens nothing
    _say(
        cast,
        server,
        "0001",
        home,
        "one",
        later + timedelta(seconds=60),
        began=began,
        octets=30,
        kind="stop",
    )
    _say(cast, server, "0001", home, "one", later, began=began, octets=20)
    assert _of(cast, server, "0001") == [(None, home, "closed")]

    # another login on that number is a session of its own
    _say(cast, server, "0002", home, None, now, began=began, octets=10)
    _say(cast, server, "0002", other, "one", later, began=began, octets=20)
    assert _of(cast, server, "0002") == sorted(
        [(None, home, "active"), ("one", other, "active")], key=str
    )

    # another start is a session of its own
    _say(cast, server, "0003", home, None, now, began=began, octets=10)
    _say(cast, server, "0003", home, "one", later, began=now, octets=20)
    assert _of(cast, server, "0003") == sorted(
        [(None, home, "active"), ("one", home, "active")], key=str
    )


def test_use_of_an_old_session_is_counted_once(cast: Cast) -> None:
    held = Held()
    service: UUID = internet_service(cast, held, f"walk:{held.run}")
    with cast.staff("office", frozenset()) as ctx:
        name = login_of(ctx, service).username
    number = f"s-{held.run[:8]}"
    now = datetime.now(UTC)
    began = now - timedelta(minutes=10)
    _say(cast, "nas-a", number, name, None, now, began=began, octets=10)
    _say(
        cast,
        "nas-a",
        number,
        name,
        "one",
        now + timedelta(seconds=60),
        began=began,
        octets=30,
    )
    for _ in range(2):
        cast.run_job("usage", "count_usage")
    with cast.staff("collector", frozenset()) as ctx:
        used = ctx.db.scalar(
            select(func.coalesce(func.sum(UsageDay.total_bytes), 0)).where(
                UsageDay.tenant_id == ctx.tenant_id,
                UsageDay.service_id == service,
            )
        )
    assert int(used) == 30, "the old report and the new one were counted apart"
