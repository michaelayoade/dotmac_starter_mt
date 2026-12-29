"""A ticket with no category takes its clock stops from the ticket settings."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

from dotmac_ticketing.category_hours import clock_stops


def test_without_a_category_the_settings_say(monkeypatch) -> None:
    answers = iter([None, (True, False, True)])
    db = SimpleNamespace(
        execute=lambda _: SimpleNamespace(one_or_none=lambda: next(answers))
    )
    scope = SimpleNamespace(tenant_id=uuid4())
    stops = clock_stops(db, scope=scope, ticket_id=uuid4())
    assert stops == {"waiting_on_customer": True, "on_hold": False, "pending": True}
