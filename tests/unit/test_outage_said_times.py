"""A declared outage may say it began earlier and when it really ended."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from dotmac_network_assurance import commands
from dotmac_network_assurance.models import Incident, IncidentEvent
from sqlalchemy import select

from tests.unit.test_alarm_to_outage import db  # noqa: F401

NOW = datetime(2026, 5, 1, 12, 0, tzinfo=UTC)


def _declare(db, **said):  # noqa: F811
    tenant = uuid4()
    made = commands.declare(
        db,
        tenant_id=tenant,
        record_id=uuid4(),
        summary="No service in the north",
        severity="major",
        affected="",
        actor_ref="person",
        now=NOW,
        **said,
    )
    return tenant, db.get(Incident, made)


def test_it_starts_and_ends_when_said_and_keeps_why(db):  # noqa: F811
    began = NOW - timedelta(hours=3)
    tenant, row = _declare(db, began=began, why="reported late")
    commands.solve(
        db,
        tenant_id=tenant,
        incident_id=row.id,
        what="fixed",
        actor_ref="person",
        now=NOW,
        ended=NOW - timedelta(hours=1),
        why="back before we heard",
    )
    assert row.detected_at.replace(tzinfo=UTC) == began
    assert row.resolved_at.replace(tzinfo=UTC) == NOW - timedelta(hours=1)
    said = db.scalars(
        select(IncidentEvent).where(IncidentEvent.event_type == "times_said")
    ).all()
    assert [e.evidence_ref for e in said] == ["person", "person"]


@pytest.mark.parametrize(
    "said",
    [
        {"began": NOW + timedelta(minutes=1), "why": "x"},
        {"began": NOW - timedelta(hours=1)},
    ],
)
def test_no_future_and_no_time_without_a_reason(db, said):  # noqa: F811
    with pytest.raises(commands.TimeRefused):
        _declare(db, **said)
