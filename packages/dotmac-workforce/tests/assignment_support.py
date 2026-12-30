"""Helpers for the assignment tests: subject kinds as an application declares
them, in-memory ports, and the small 'application' that applies an outcome to a
ticket or project the way Sub does (the module itself never writes either)."""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from dotmac_kernel.cache import TenantScope
from dotmac_workforce import (
    AssignmentPorts,
    Candidate,
    Fact,
    PersonRole,
    RulesOutcome,
    SubjectKind,
    clear_subject_kinds,
    register_subject_kinds,
)

BASE = datetime(2026, 1, 1, tzinfo=UTC)
TICKET = "ticket"
PROJECT = "project"
PRIORITY = Fact(
    "priority", "Priority", "enum", values=("low", "medium", "high", "urgent")
)
CATEGORY = Fact("category", "Category", "category")
CHANNEL = Fact("channel", "Channel", "string")
STATUS = Fact("status", "Status", "string")
TEAM = Fact("team", "Team", "uuid")
TAGS = Fact("tags", "Tags", "string", many=True)
PLACE = Fact("place", "Place", "place")
PROJECT_TYPE = Fact("project_type", "Project type", "string")
TICKET_KIND = SubjectKind(
    TICKET,
    facts=(
        PRIORITY,
        CATEGORY,
        CHANNEL,
        STATUS,
        TEAM,
        TAGS,
        PLACE,
    ),
    single_roles=frozenset({"manager", "site_coordinator"}),
    roles=frozenset({"technician", "manager", "site_coordinator"}),
)
PROJECT_KIND = SubjectKind(
    PROJECT,
    facts=(PRIORITY, PROJECT_TYPE, TEAM, TAGS, PLACE),
    single_roles=frozenset({"manager", "project_manager", "site_coordinator"}),
    roles=frozenset({"technician", "manager", "project_manager", "site_coordinator"}),
    uncleared_roles=frozenset(
        {"technician"}
    ),  # assigned task by task, below the project
)


def declare_kinds() -> None:
    clear_subject_kinds()
    register_subject_kinds(TICKET_KIND, PROJECT_KIND)


def at(n: int = 0) -> datetime:
    return BASE + timedelta(seconds=n)


def uid(label: str) -> uuid.UUID:
    return uuid.uuid5(uuid.NAMESPACE_URL, f"made-up/{label}")


class MemoryCandidates:
    def __init__(self, teams: Mapping[uuid.UUID, Sequence[Candidate]]) -> None:
        self.teams = {k: list(v) for k, v in teams.items()}

    def members(
        self, db: Any, scope: TenantScope, team_id: uuid.UUID
    ) -> Sequence[Candidate]:
        return list(self.teams.get(team_id, ()))


class MemoryLoads:
    def __init__(self, counts: Mapping[uuid.UUID, int] | None = None) -> None:
        self.counts: dict[uuid.UUID, int] = dict(counts or {})

    def open_counts(
        self,
        db: Any,
        scope: TenantScope,
        subject_type: str,
        person_ids: Sequence[uuid.UUID],
    ) -> Mapping[uuid.UUID, int]:
        return {p: self.counts.get(p, 0) for p in person_ids}


def ports(
    teams: Mapping[uuid.UUID, Sequence[Candidate]], counts=None
) -> AssignmentPorts:  # type: ignore[no-untyped-def]
    return AssignmentPorts(MemoryCandidates(teams), MemoryLoads(counts))


def people_set(outcome: RulesOutcome) -> set[tuple[str, uuid.UUID]]:
    return {(p.role, p.person_id) for p in outcome.people}


def roles(*pairs: tuple[str, uuid.UUID]) -> tuple[PersonRole, ...]:
    return tuple(PersonRole(r, p) for r, p in pairs)
