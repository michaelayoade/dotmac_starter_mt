"""Test support: ports for the ticketing tests, on the kernel's own tables.

People are kernel parties holding a role that grants ``ticketing.work``; audit
and events go to the kernel's audit trail and outbox. An application writes its
own ports; the package ships none.

Teams: the kernel has none, so these offer none.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any
from uuid import UUID

from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.messaging.outbox import enqueue_event
from dotmac_kernel.models import Party, PartyRoleGrant, Role
from dotmac_kernel.models import PartyType as KernelPartyType
from dotmac_kernel.permissions import active_permissions
from dotmac_kernel.query import escape_like
from dotmac_ticketing.contracts import (
    NO_GUARD,
    AssignablePerson,
    AssignableQuery,
    AssignCheck,
    NameRequest,
    TeamMembersQuery,
    TeamQuery,
)
from dotmac_ticketing.ports import (
    AssignableTeam,
    AuditEntry,
    TicketEvent,
    TicketingPorts,
)
from sqlalchemy import Select, or_, select
from sqlalchemy.orm import Session

WORK_PERMISSION = "ticketing.work"


def _work_role_slugs() -> tuple[str, ...]:
    spec = active_permissions().spec(WORK_PERMISSION)
    return tuple(spec.default_roles) if spec is not None else ()


def _role_name_holders(tenant_id: UUID) -> Select[tuple[UUID]]:
    """Who holds the work right, judged by role NAME (the permission's suggested
    roles). It ignores stored role rights, end dates, scope and inactive roles,
    so it can offer the wrong people; it opens nothing. To be replaced by the
    kernel's own "who holds this" query."""
    slugs = _work_role_slugs()
    return (
        select(PartyRoleGrant.party_id)
        .join(
            Role,
            (Role.tenant_id == PartyRoleGrant.tenant_id)
            & (Role.id == PartyRoleGrant.role_id),
        )
        .where(
            PartyRoleGrant.tenant_id == tenant_id,
            Role.slug.in_(slugs or ("\x00no-role",)),
        )
    )


#: A query for the ids of the parties in a tenant that may be assigned work. A
#: query, not a list, so search and limit stay in the database.
Holders = Callable[[UUID], Select[tuple[UUID]]]


def _assignable_query(tenant_id: UUID, holders: Holders) -> Select[tuple[Party]]:
    return select(Party).where(
        Party.tenant_id == tenant_id,
        Party.party_type == KernelPartyType.person,
        Party.is_active.is_(True),
        Party.id.in_(holders(tenant_id)),
    )


class KernelPeople:
    """Staff are active kernel persons holding a role that grants the work
    permission. Nobody is assignable when the permission is undeclared. The
    kernel has no teams, so this default offers none and refuses any team."""

    def __init__(self, holders: Holders = _role_name_holders) -> None:
        self._holders = holders

    def assignable(
        self, db: Session, scope: TenantScope, query: AssignableQuery
    ) -> Sequence[AssignablePerson]:
        if not _work_role_slugs():
            return []
        statement = _assignable_query(scope.tenant_id, self._holders)
        text = query.text
        if text and text.strip():
            like = f"%{escape_like(text.strip())}%"
            statement = statement.where(
                or_(
                    Party.display_name.ilike(like, escape="\\"),
                    Party.email.ilike(like, escape="\\"),
                )
            )
        rows = db.scalars(
            statement.order_by(Party.display_name.asc(), Party.id.asc()).limit(
                max(1, min(query.limit, 200))
            )
        ).all()
        return [AssignablePerson(p.id, p.display_name, p.email) for p in rows]

    def can_be_assigned(
        self, db: Session, scope: TenantScope, check: AssignCheck
    ) -> bool:
        if check.person_id is None:
            return True
        if not _work_role_slugs():
            return False
        found = db.scalar(
            _assignable_query(scope.tenant_id, self._holders)
            .where(Party.id == check.person_id)
            .limit(1)
        )
        return found is not None

    def can_team_be_assigned(
        self, db: Session, scope: TenantScope, check: AssignCheck
    ) -> bool:
        return False

    def team_members(
        self, db: Session, scope: TenantScope, query: TeamMembersQuery
    ) -> Sequence[AssignablePerson]:
        return []

    def names(
        self, db: Session, scope: TenantScope, request: NameRequest
    ) -> Mapping[UUID, str]:
        if request.kind not in ("staff", "customer", "employee") or not request.ids:
            return {}
        rows = db.execute(
            select(Party.id, Party.display_name).where(
                Party.tenant_id == scope.tenant_id, Party.id.in_(list(request.ids))
            )
        ).all()
        return {r[0]: r[1] for r in rows}

    def teams(
        self, db: Session, scope: TenantScope, query: TeamQuery
    ) -> Sequence[AssignableTeam]:
        return []


class KernelRecorder:
    """Audit and outbox through the kernel, in the caller's session."""

    def audit(self, db: Session, scope: TenantScope, entry: AuditEntry) -> None:
        actor = entry.actor
        # Only a person has a party; a rule, a timer or an import is recorded as
        # the system, with its kind and reference in the details.
        about: dict[str, Any] = {
            "tenant_id": scope.tenant_id,
            "action": entry.action,
            "entity_type": "ticket",
            "entity_id": str(entry.ticket_id),
            "details": {**entry.details, "actor_kind": actor.kind},
        }
        if actor.party_id:
            write_audit_event(
                db,
                actor_party_id=actor.party_id,
                actor_type="user",
                actor_id=str(actor.party_id),
                **about,
            )
        else:
            write_audit_event(db, actor_type="system", actor_id=actor.ref, **about)

    def emit(self, db: Session, scope: TenantScope, event: TicketEvent) -> None:
        enqueue_event(
            db,
            tenant_id=scope.tenant_id,
            event_type=event.event_type,
            payload=dict(event.payload),
        )


def reference_ports(
    next_number: Callable[[Session, TenantScope, str], str],
) -> TicketingPorts:
    """The default bundle: kernel people, kernel recorder, and NO guard (said
    out loud, not defaulted)."""
    return TicketingPorts(
        people=KernelPeople(),
        recorder=KernelRecorder(),
        guard=NO_GUARD,
        next_number=next_number,
    )


__all__ = ["KernelPeople", "KernelRecorder", "reference_ports"]
