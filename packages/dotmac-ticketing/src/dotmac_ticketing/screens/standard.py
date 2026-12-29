"""The ticketing ports for an app that keeps people, history and events in the
kernel: one place, so no app writes its own copy.

* People: active staff who hold ``ticketing.work`` now (role not ended, not
  held), asked of the kernel. No teams.
* Numbers: the ``ticket`` series, given by whatever is composed to give numbers.
* The customer of a ticket is the ticket's own ``customer_id``.

An app with its own ports installs those instead and doesn't call this.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5

import sqlalchemy as sa
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.messaging.outbox import enqueue_event
from dotmac_kernel.models import Party, PartyRoleGrant, PartyType
from dotmac_kernel.person_now import person_now
from dotmac_kernel.query import escape_like
from dotmac_kernel.record_numbers import give_one, series_rule
from dotmac_kernel.transactions import conflict_savepoint
from dotmac_kernel.web_surfaces import STAFF
from dotmac_ui.entities import EntityKindSpec, EntityRef, EntityTable
from dotmac_ui.previews import PreviewViewer, RecordPreview
from sqlalchemy import Select
from sqlalchemy.orm import Session

from dotmac_ticketing.contracts import (
    NO_GUARD,
    AssignablePerson,
    AssignableQuery,
    AssignCheck,
    LinkKind,
    NameRequest,
    TeamMembersQuery,
    TeamQuery,
)
from dotmac_ticketing.models import TenantTicket
from dotmac_ticketing.ports import (
    AssignableTeam,
    AuditEntry,
    TicketEvent,
    TicketingPorts,
    install_ticketing_ports,
)
from dotmac_ticketing.screens.ports import (
    ScreenPorts,
    install_screen_ports,
    ticket_kind_spec,
)

WORK = "ticketing.work"
#: The most people with any role that are asked for their rights.
_MOST = 200
_NUMBER = series_rule("Ticket number", series="ticket", prefix="TKT")


class StaffPeople:
    def _holds(self, db: Session, tenant_id: UUID, person_id: UUID) -> bool:
        person = person_now(db, tenant_id, person_id, STAFF)
        return person is not None and WORK in person.permissions

    def assignable(
        self, db: Session, scope: TenantScope, query: AssignableQuery
    ) -> Sequence[AssignablePerson]:
        statement = sa.select(Party.id, Party.display_name, Party.email).where(
            Party.tenant_id == scope.tenant_id,
            Party.party_type == PartyType.person,
            Party.is_active.is_(True),
            Party.id.in_(
                sa.select(PartyRoleGrant.party_id).where(
                    PartyRoleGrant.tenant_id == scope.tenant_id
                )
            ),
        )
        if query.text and query.text.strip():
            like = f"%{escape_like(query.text.strip())}%"
            statement = statement.where(
                sa.or_(
                    Party.display_name.ilike(like, escape="\\"),
                    Party.email.ilike(like, escape="\\"),
                )
            )
        rows = db.execute(
            statement.order_by(Party.display_name, Party.id).limit(_MOST)
        ).all()
        most = max(1, min(query.limit, _MOST))
        found: list[AssignablePerson] = []
        for party_id, name, email in rows:
            if len(found) < most and self._holds(db, scope.tenant_id, party_id):
                found.append(AssignablePerson(party_id, name, email))
        return found

    def can_be_assigned(
        self, db: Session, scope: TenantScope, check: AssignCheck
    ) -> bool:
        if check.person_id is None:
            return True
        return self._holds(db, scope.tenant_id, check.person_id)

    def can_team_be_assigned(
        self, db: Session, scope: TenantScope, check: AssignCheck
    ) -> bool:
        return False

    def teams(
        self, db: Session, scope: TenantScope, query: TeamQuery
    ) -> Sequence[AssignableTeam]:
        return []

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
            sa.select(Party.id, Party.display_name).where(
                Party.tenant_id == scope.tenant_id, Party.id.in_(list(request.ids))
            )
        ).all()
        return {row[0]: row[1] for row in rows}


class KernelRecorder:
    """Audit and event through the kernel, in the caller's save."""

    def audit(self, db: Session, scope: TenantScope, entry: AuditEntry) -> None:
        actor = entry.actor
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


def next_number(db: Session, scope: TenantScope, key: str) -> str:
    """The same key is given the same number."""
    record_id = uuid5(NAMESPACE_URL, f"ticket:{scope.tenant_id}:{key}")
    column = TenantTicket.__table__.c.number
    return give_one(db, scope.tenant_id, column, _NUMBER, record_id)


class TicketCustomers:
    """The subject of a ticket is its own ``customer_id``. Names are shown by
    the record's customer link, so none are read here."""

    label = "Customer"

    def options(
        self, db: Session, scope: TenantScope, text: str, viewer: PreviewViewer
    ) -> Sequence[EntityRef]:
        return []

    def attach(
        self, db: Session, scope: TenantScope, ticket_id: UUID, subject_id: UUID
    ) -> None:
        ticket = db.get(TenantTicket, ticket_id, with_for_update=True)
        if ticket is None or ticket.tenant_id != scope.tenant_id:
            raise LookupError("no such ticket")
        # the table's own key refuses a customer of another organisation
        ticket.customer_id = subject_id
        db.flush()

    def for_tickets(
        self,
        db: Session,
        scope: TenantScope,
        ticket_ids: Sequence[UUID],
        viewer: PreviewViewer,
    ) -> Mapping[UUID, EntityRef]:
        return {}

    def ticket_ids(self, scope: TenantScope, subject_id: UUID) -> Select[Any]:
        return sa.select(TenantTicket.id).where(
            TenantTicket.tenant_id == scope.tenant_id,
            TenantTicket.customer_id == subject_id,
        )

    def panel(
        self, db: Session, scope: TenantScope, subject_id: UUID, viewer: PreviewViewer
    ) -> RecordPreview | None:
        return None


def install(*, link_kinds: Sequence[LinkKind] = ()) -> None:
    """Once, where the app is composed. ``link_kinds`` are what the app's other
    modules hang on a ticket."""
    install_ticketing_ports(
        TicketingPorts(
            people=StaffPeople(),
            recorder=KernelRecorder(),
            guard=NO_GUARD,
            next_number=next_number,
            # an outage's tickets carry it, where outages are kept
            link_kinds=(*link_kinds, LinkKind("outage", "Outage")),
        )
    )
    install_screen_ports(
        ScreenPorts(
            EntityTable(
                [
                    ticket_kind_spec(),
                    EntityKindSpec(
                        "customer", "/admin/customers/{id}", "customers.read"
                    ),
                ]
            ),
            TicketCustomers(),
            conflict_savepoint,
        )
    )


__all__ = [
    "KernelRecorder",
    "StaffPeople",
    "TicketCustomers",
    "install",
    "next_number",
]
