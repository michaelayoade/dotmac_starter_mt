"""The application's side, as plain in-memory fakes (made-up data only)."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from dotmac_kernel.cache import TenantScope
from dotmac_support_flows import AppFacts, Fault
from dotmac_ticketing.contracts import AssignablePerson
from dotmac_ticketing.ports import AssignableTeam, AuditEntry, TicketEvent


class People:
    def assignable(self, db, scope, query):  # type: ignore[no-untyped-def]
        return []

    def can_be_assigned(self, db, scope, check):  # type: ignore[no-untyped-def]
        return True

    def can_team_be_assigned(self, db, scope, check):  # type: ignore[no-untyped-def]
        return True

    def teams(self, db, scope, query):  # type: ignore[no-untyped-def]
        return [AssignableTeam(uuid.uuid4(), "Team")]

    def team_members(self, db, scope, query):  # type: ignore[no-untyped-def]
        return [AssignablePerson(uuid.uuid4(), "P", None)]

    def names(self, db, scope, request):  # type: ignore[no-untyped-def]
        return dict.fromkeys(request.ids, "n")


class Recorder:
    def __init__(self) -> None:
        self.audits: list[AuditEntry] = []
        self.events: list[TicketEvent] = []

    def audit(self, db, scope, entry):  # type: ignore[no-untyped-def]
        self.audits.append(entry)

    def emit(self, db, scope, event):  # type: ignore[no-untyped-def]
        self.events.append(event)


class Facts:
    """What only the application knows: the customer and the place."""

    def __init__(self) -> None:
        self.requester = "customer-1"
        self.place_for_all: tuple[str, ...] = ()

    def app_facts_of(
        self, db: Any, scope: TenantScope, ticket_id: uuid.UUID
    ) -> AppFacts:
        return AppFacts(
            requester_ref=self.requester,
            requester_label="Made Up",
            place=self.place_for_all,
        )


class Wake:
    def __init__(self) -> None:
        self.calls: list[tuple[str, datetime | None]] = []

    def wake_at(self, db, scope, purpose, at):  # type: ignore[no-untyped-def]
        self.calls.append((purpose, at))


class Participants:
    def watchers_for(self, db, scope, subject_type, subject_id):  # type: ignore[no-untyped-def]
        return []


class Faults:
    def __init__(self) -> None:
        self.rows: dict[str, Fault] = {}

    def record(self, db, scope, fault):  # type: ignore[no-untyped-def]
        self.rows[fault.key] = fault

    def due(self, db, scope, now: datetime, limit: int) -> Sequence[Fault]:  # type: ignore[no-untyped-def]
        return [
            f for f in self.rows.values() if f.next_try_at <= now and not f.given_up
        ][:limit]

    def earliest_retry(self, db, scope):  # type: ignore[no-untyped-def]
        times = [f.next_try_at for f in self.rows.values() if not f.given_up]
        return min(times) if times else None

    def settle(self, db, scope, key):  # type: ignore[no-untyped-def]
        self.rows.pop(key, None)
