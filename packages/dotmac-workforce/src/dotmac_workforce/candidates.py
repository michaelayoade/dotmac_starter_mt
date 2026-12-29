"""A ready `CandidatePort` over this module's own team memberships."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.display import company_day
from dotmac_kernel.employment import employment_road
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_workforce._store import tenant_of
from dotmac_workforce.contracts import Candidate
from dotmac_workforce.models import (
    TeamMembership,
    WorkforceAvailability,
    WorkforceTeam,
)


def gone_by(
    db: Session, tenant_id: UUID, person_ids: Sequence[UUID], moment: datetime
) -> set[UUID]:
    """Of these, who has left by the day of ``moment``, where the employment
    records are kept."""
    road = employment_road()
    if road is None or road.left is None or not person_ids:
        return set()
    day = company_day(db, tenant_id, moment)
    gone = road.left(db, tenant_id, day).subquery()
    column = next(iter(gone.c))
    return set(db.scalars(select(column).where(column.in_(list(person_ids)))))


class WorkforceCandidates:
    """Active members of a team, with their availability and weight.

    A member whose `worker_reference` is not a person id (UUID) cannot be chosen
    by a rule. It is not offered, and `unusable` names it so the decision's
    trace shows it with the reason."""

    def __init__(
        self,
        left: Callable[[Session, TenantScope, Sequence[UUID]], Sequence[UUID]]
        | None = None,
        *,
        at: datetime | None = None,
        until: datetime | None = None,
    ) -> None:
        """``at`` and ``until``: when the work is, so that who is away or gone
        is judged then. Without them, now."""
        self._left = left
        self._at, self._until = at, until

    @staticmethod
    def _takes_work(db: Session, scope: TenantScope, team_id: UUID) -> bool:
        """An active team that has not switched automatic assignment off."""
        return (
            db.scalar(
                select(WorkforceTeam.id).where(
                    WorkforceTeam.tenant_id == tenant_of(scope),
                    WorkforceTeam.id == team_id,
                    WorkforceTeam.active.is_(True),
                    WorkforceTeam.auto_assign.is_(True),
                )
            )
            is not None
        )

    def departed(
        self, db: Session, scope: TenantScope, person_ids: Sequence[UUID]
    ) -> Sequence[UUID]:
        """Who a rule naming a person must pass over: who has left, and who
        said they are away at the time of the work."""
        if not person_ids:
            return []
        left = list(self._left_of(db, scope, person_ids))
        away = self._away(db, scope, self._at or datetime.now(UTC))
        return left + [
            one for one in person_ids if str(one) in away and one not in left
        ]

    def _left_of(
        self, db: Session, scope: TenantScope, person_ids: Sequence[UUID]
    ) -> Sequence[UUID]:
        """People who have left, by the application's own answer or else by the
        employment records. This module does not guess from old memberships (a
        manager who left one field team is still staff)."""
        if self._left is not None:
            return list(self._left(db, scope, list(person_ids)))
        moment = self._at or datetime.now(UTC)
        return list(gone_by(db, tenant_of(scope), person_ids, moment))

    def _away(self, db: Session, scope: TenantScope, moment: datetime) -> set[str]:
        return set(
            db.scalars(
                select(WorkforceAvailability.worker_reference).where(
                    WorkforceAvailability.tenant_id == tenant_of(scope),
                    WorkforceAvailability.available.is_(False),
                    WorkforceAvailability.withdrawn_at.is_(None),
                    WorkforceAvailability.starts_at < self._until
                    if self._until is not None and self._until > moment
                    else WorkforceAvailability.starts_at <= moment,
                    WorkforceAvailability.ends_at > moment,
                )
            )
        )

    def unusable(
        self, db: Session, scope: TenantScope, team_id: UUID
    ) -> Sequence[tuple[str, str]]:
        if not self._takes_work(db, scope, team_id):
            return []
        rows = db.scalars(
            select(TeamMembership.worker_reference).where(
                TeamMembership.tenant_id == tenant_of(scope),
                TeamMembership.team_id == team_id,
                TeamMembership.active.is_(True),
                TeamMembership.left_at.is_(None),
            )
        ).all()
        found: list[tuple[str, str]] = []
        for ref in sorted(rows):
            try:
                UUID(ref)
            except ValueError:
                found.append((ref, "not_a_person_id"))
        return found

    def members(
        self, db: Session, scope: TenantScope, team_id: UUID
    ) -> Sequence[Candidate]:
        if not self._takes_work(db, scope, team_id):
            return []
        rows = db.scalars(
            select(TeamMembership).where(
                TeamMembership.tenant_id == tenant_of(scope),
                TeamMembership.team_id == team_id,
                TeamMembership.active.is_(True),
                TeamMembership.left_at.is_(None),
            )
        ).all()
        moment = self._at or datetime.now(UTC)
        away = self._away(db, scope, moment)
        ids: list[UUID] = []
        for row in rows:
            try:
                ids.append(UUID(row.worker_reference))
            except ValueError:
                continue
        gone = set(self._left_of(db, scope, ids)) if ids else set()
        found: list[Candidate] = []
        for row in rows:
            try:
                person = UUID(row.worker_reference)
            except ValueError:
                continue
            if person in gone:
                continue
            free = row.available and str(person) not in away
            found.append(Candidate(person, free, row.weight))
        return found


__all__ = ["WorkforceCandidates"]
