"""Choosing who goes, by the workforce rules: the link of visits and Workforce.

Importing this module needs ``dotmac_workforce``, so it is composed only where
both modules are; the application binds `choose` with ``bind_planner``. Who may
(team, skills as tags), who is
there (availability) and who has least to do are the rules' own answers.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import datetime
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.lists import ListContext
from dotmac_kernel.models import Party
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.records import Entry
from dotmac_workforce.assignment import propose
from dotmac_workforce.assignment_rules import bind_loads, decisions
from dotmac_workforce.candidates import WorkforceCandidates
from dotmac_workforce.conditions import Fact
from dotmac_workforce.contracts import Candidate, RuleRequest, SubjectKind
from dotmac_workforce.models import AssignmentDecision
from dotmac_workforce.ports import AssignmentPorts, register_subject_kinds

from dotmac_work_orders.field import crew
from dotmac_work_orders.models import WorkOrder
from dotmac_work_orders.records import nobody_because

SUBJECT = "work_orders.visit"
_ROLE = "installer"
_OPEN = ("scheduled", "dispatched", "in_progress", "paused")

register_subject_kinds(
    SubjectKind(
        SUBJECT,
        facts=(
            Fact("visit_category", "Sort of visit", "string"),
            # "priority" and "category" are the tickets' list and tree; a visit's are
            # free text
            Fact("visit_priority", "Priority", "string"),
            Fact("status", "Status", "string"),
            Fact("tags", "Skills asked for", "string", many=True),
        ),
        single_roles=frozenset({_ROLE}),
        roles=frozenset({_ROLE}),
        takes_team=False,
        not_tried="Skills, shifts and other visits were not looked at.",
    )
)


class _OpenVisits:
    def open_counts(
        self,
        db: Any,
        scope: TenantScope,
        subject_type: str,
        person_ids: Sequence[UUID],
    ) -> Mapping[UUID, int]:
        rows = db.execute(
            sa.select(WorkOrder.installer_id, sa.func.count())
            .where(
                WorkOrder.tenant_id == scope.tenant_id,
                WorkOrder.installer_id.in_(person_ids),
                WorkOrder.status.in_(_OPEN),
            )
            .group_by(WorkOrder.installer_id)
        ).all()
        found = {person: int(number) for person, number in rows}
        return {person: found.get(person, 0) for person in person_ids}


class _Crewed(WorkforceCandidates):
    """The team's people, less whoever can't go to this visit: the rules then
    pick the next one who fits."""

    def __init__(self, db: Any, visit: WorkOrder, **when: Any) -> None:
        super().__init__(**when)
        self._db, self._visit = db, visit
        self.refused: dict[UUID, str] = {}
        self._teams: dict[UUID, set[UUID]] = {}
        self._named: set[UUID] = set()

    def _against(self, person: UUID) -> bool:
        speaks = crew()
        why = () if speaks is None else speaks.against(self._db, self._visit, person)
        if why:
            # why somebody is away is private
            self.refused[person] = ", ".join(
                dict.fromkeys(
                    "not available" if word.startswith("away") else word for word in why
                )
            )
        return bool(why)

    def members(
        self, db: Any, scope: TenantScope, team_id: UUID
    ) -> Sequence[Candidate]:
        found = []
        for one in super().members(db, scope, team_id):
            refused = self._against(one.person_id)
            if not one.available:
                self.refused.setdefault(one.person_id, "not available")
            found.append(replace(one, available=one.available and not refused))
        self._teams[team_id] = {one.person_id for one in found}
        return found

    def departed(
        self, db: Any, scope: TenantScope, person_ids: Sequence[UUID]
    ) -> Sequence[UUID]:
        """For a rule that names its people."""
        self._named = set(person_ids)
        gone = set(super().departed(db, scope, person_ids))
        for person in person_ids:
            if not self._against(person) and person in gone:
                self.refused[person] = "not available"
        return [p for p in person_ids if p in gone or p in self.refused]

    def unusable(
        self, db: Any, scope: TenantScope, team_id: UUID | None
    ) -> Sequence[tuple[str, str]]:
        found = list(super().unusable(db, scope, team_id)) if team_id else []
        asked = self._named | (self._teams.get(team_id, set()) if team_id else set())
        self._named = set()
        return found + [
            (str(person), why)
            for person, why in sorted(self.refused.items(), key=str)
            if person in asked
        ]


bind_loads(SUBJECT, _OpenVisits())


def chosen_decisions(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> list[Entry]:
    """What the rules chose for this visit, and why."""
    return decisions(
        ctx,
        AssignmentDecision.subject_type == SUBJECT,
        AssignmentDecision.subject_reference == record_id,
        limit=limit,
        offset=offset,
    )


def choose(db: Any, tenant_id: UUID, visit: WorkOrder, now: datetime) -> UUID | None:
    skills = tuple(s.strip() for s in (visit.skills or "").split(",") if s.strip())
    candidates = _Crewed(
        db, visit, at=visit.scheduled_start or now, until=visit.scheduled_end
    )
    outcome = propose(
        db,
        scope=TenantScope(tenant_id),
        request=RuleRequest(
            subject_type=SUBJECT,
            subject_reference=str(visit.id),
            facts={
                "visit_category": visit.work_type or "",
                "visit_priority": visit.priority,
                "status": visit.status,
                "tags": skills,
            },
            current_team_id=None,
            current_people=(),
            chosen_by_person=frozenset(),
            at=visit.scheduled_start or now,
        ),
        ports=AssignmentPorts(
            candidates=candidates,
            loads=_OpenVisits(),
        ),
    )
    person = next((p.person_id for p in outcome.people if p.role == _ROLE), None)
    if person is None and candidates.refused:
        names = dict(
            db.execute(
                sa.select(Party.id, Party.display_name).where(
                    Party.tenant_id == tenant_id,
                    Party.id.in_(list(candidates.refused)),
                )
            ).all()
        )
        nobody_because(
            [f"{names.get(p, '')}: {why}" for p, why in candidates.refused.items()]
        )
    return person


#: Composed only where visits and workforce are both there, so the rules know a
#: visit; the application still binds `choose`.
module = ModuleManifest(
    code="work_orders_workforce",
    version="0.1.0",
    joins=("work_orders", "workforce"),
    effects=("none",),
)

__all__ = ["chosen_decisions", "module", "SUBJECT", "choose"]
