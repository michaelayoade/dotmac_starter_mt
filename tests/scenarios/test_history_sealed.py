"""The history is sealed, checked and found whole, by the functions the relay's
hourly job runs.

The job is given this company alone, and the hour is closed by sealing as of two
hours from now. Written new, not run.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from dotmac_kernel.history_seals import seal_closed_hours, seal_every_company
from dotmac_kernel.models import AuditSealCheck
from dotmac_kernel.testing.commands import tenant_session
from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import select

from tests.scenarios.journey import Held, make
from tests.scenarios.people import Cast


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E80", part=True)
def test_the_history_is_sealed_and_checked(cast: Cast) -> None:
    held = Held()
    # something to seal: a ticket somebody of the desk makes
    with cast.acting("sealing agent", "agent") as ctx:
        make(
            ctx,
            held,
            f"walk:{held.run}:ticket",
            "ticket",
            "ticket",
            given={"title": "Made-up fault", "customer": ""},
        )
    later = datetime.now(UTC) + timedelta(hours=2)
    with tenant_session(cast.engine, cast.organisation) as db:
        assert seal_closed_hours(db, cast.organisation, later) >= 1, "nothing sealed"

    @contextmanager
    def only_this_company() -> Iterator[Any]:
        yield SimpleNamespace(scalars=lambda query: [cast.organisation])

    runtime = SimpleNamespace(
        resolver_session=only_this_company,
        tenant_session=lambda company: tenant_session(cast.engine, company),
    )
    seal_every_company(runtime, stop=threading.Event())
    with tenant_session(cast.engine, cast.organisation) as db:
        found = db.scalars(
            select(AuditSealCheck)
            .where(AuditSealCheck.tenant_id == cast.organisation)
            .order_by(AuditSealCheck.checked_at.desc())
            .limit(1)
        ).one()
        assert found.seals >= 1 and found.problems == 0, found.said
