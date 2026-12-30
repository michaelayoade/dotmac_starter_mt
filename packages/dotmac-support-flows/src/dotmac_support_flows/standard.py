"""The ticket wiring for an app that keeps people and events in the kernel: one
place, so no app writes its own copy. Call `install` after the ticket ports are
installed; it adds the flow to them.

Deadlines, escalations, assignment rules (Workforce's, switched off until an
administrator switches them on) and rating requests run inside each ticket save,
and the `due` job does the timed part. Nothing here sends a message: who is
told is the escalation policies an administrator keeps (none to start with) and
the rating mail, which is off until switched on."""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.jobs import JobOutcome
from dotmac_kernel.messaging.outbox import enqueue_event
from dotmac_kernel.models import Party
from dotmac_kernel.query import escape_like
from dotmac_operational_escalations import (
    STARTING_SEVERITIES,
    Case,
    EscalationPorts,
    install_cases,
    install_escalation_ports,
    raised_by_events,
    set_severities,
)
from dotmac_response_obligations import (
    ObligationPorts,
    SavePolicy,
    find_policy,
    install_obligation_ports,
    save_policy,
    set_stops,
)
from dotmac_ticketing import (
    AssignablePerson,
    AssignableTeam,
    CategorySaved,
    Status,
    TicketChange,
    bind_working_hours,
    due_categories,
    get_ticket,
    install_ticketing_ports,
    open_counts_of,
    tell_due_hours,
    ticket_held,
    ticketing_ports,
)
from dotmac_ticketing.screens.ports import bind_confirmation_mail, recipient_of
from dotmac_workforce import (
    AssignmentPorts,
    WorkforceCandidates,
    bind_loads,
    register_subject_kinds,
    teams_seen,
)
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from dotmac_support_flows import calendar
from dotmac_support_flows.confirmation_page import send_link
from dotmac_support_flows.contracts import (
    AppFacts,
    Fault,
    FlowConfig,
    FlowPorts,
    subject_kind,
)
from dotmac_support_flows.due import run_due
from dotmac_support_flows.models import FlowFault
from dotmac_support_flows.setup_state import ASKED, INSTALLED
from dotmac_support_flows.ticket_flow import (
    FINISHED_CLASSES,
    TicketFlow,
    class_of,
)

_POLICY_NAME = "Tickets"


class _Events:
    """Both modules hand over one event; the kernel's outbox carries it."""

    def emit(self, db: Session, scope: TenantScope, event: Any) -> None:
        enqueue_event(
            db,
            tenant_id=scope.tenant_id,
            event_type=event.event_type,
            payload=dict(event.payload),
        )


class _Customer:
    """Who is asked to rate: the person of the ticket's customer account. No
    customer, or no Customers module: nobody is asked."""

    def app_facts_of(
        self, db: Session, scope: TenantScope, ticket_id: UUID
    ) -> AppFacts:
        ticket = get_ticket(db, scope=scope, ticket_id=ticket_id, required=False)
        if ticket is None or ticket.customer_id is None:
            return AppFacts()
        # who the answer goes to: a colleague who opened it, else the account
        person = recipient_of(db, scope.tenant_id, ticket)
        if person is None:
            return AppFacts()
        party = db.get(Party, person)
        return AppFacts(
            requester_ref=str(person),
            requester_label=party.display_name if party else None,
        )


class _Loads:
    """How many unfinished tickets each person holds."""

    def open_counts(
        self,
        db: Session,
        scope: TenantScope,
        subject_type: str,
        person_ids: Sequence[UUID],
    ) -> Mapping[UUID, int]:
        finished = [
            s.value for s in Status if s.lifecycle_class.value in FINISHED_CLASSES
        ]
        return open_counts_of(db, scope.tenant_id, person_ids, finished)


class _WithTeams:
    """The app's people port, with Workforce's teams as the ticket teams."""

    def __init__(self, people: Any) -> None:
        self._people = people

    # each method is said: the port check does not see what is only passed on
    def assignable(self, db: Session, scope: TenantScope, query: Any) -> Any:
        return self._people.assignable(db, scope, query)

    def can_be_assigned(self, db: Session, scope: TenantScope, check: Any) -> bool:
        return self._people.can_be_assigned(db, scope, check)

    def _team(self, scope: TenantScope) -> Any:
        """``(the question, its columns)`` of the teams in use."""
        teams = teams_seen(scope.tenant_id).subquery()
        return select(teams.c.id, teams.c.name).where(teams.c.active.is_(True)), teams.c

    def can_team_be_assigned(self, db: Session, scope: TenantScope, check: Any) -> bool:
        if check.team_id is None:
            return True
        found, team = self._team(scope)
        return db.scalar(found.where(team.id == check.team_id)) is not None

    def teams(
        self, db: Session, scope: TenantScope, query: Any
    ) -> Sequence[AssignableTeam]:
        found, team = self._team(scope)
        found = found.order_by(team.name)
        if query.text and query.text.strip():
            found = found.where(
                team.name.ilike(f"%{escape_like(query.text.strip())}%", escape="\\")
            )
        return [
            AssignableTeam(row.id, row.name)
            for row in db.execute(found.limit(query.limit))
        ]

    def team_members(
        self, db: Session, scope: TenantScope, query: Any
    ) -> Sequence[AssignablePerson]:
        members = WorkforceCandidates().members(db, scope, query.team_id)
        ids = {m.person_id for m in members[: query.limit]}
        if not ids:
            return []
        rows = db.execute(
            select(Party.id, Party.display_name, Party.email)
            .where(Party.tenant_id == scope.tenant_id, Party.id.in_(ids))
            .order_by(Party.display_name, Party.id)
        )
        return [AssignablePerson(*row) for row in rows]

    def names(
        self, db: Session, scope: TenantScope, request: Any
    ) -> Mapping[UUID, str]:
        if request.kind != "team":
            return self._people.names(db, scope, request)
        teams = teams_seen(scope.tenant_id).subquery()
        rows = db.execute(
            select(teams.c.id, teams.c.name).where(teams.c.id.in_(list(request.ids)))
        )
        return {row[0]: row[1] for row in rows}


class _Wake:
    """The `due` job runs every minute; a hint adds nothing to that."""

    def wake_at(
        self, db: Session, scope: TenantScope, purpose: str, at: datetime | None
    ) -> None:
        return None


class _Nobody:
    def watchers_for(
        self, db: Session, scope: TenantScope, subject_type: str, subject_id: UUID
    ) -> Sequence[tuple[str, str]]:
        return ()


class StoredFaults:
    def record(self, db: Session, scope: TenantScope, fault: Fault) -> None:
        row = db.scalar(
            select(FlowFault).where(
                FlowFault.tenant_id == scope.tenant_id, FlowFault.key == fault.key
            )
        )
        if row is None:
            row = FlowFault(tenant_id=scope.tenant_id, key=fault.key)
            db.add(row)
        row.kind = fault.kind
        row.subject_id = fault.subject_id
        row.code = fault.code
        row.attempts = fault.attempts
        row.next_try_at = fault.next_try_at
        row.payload = dict(fault.payload)
        row.given_up = fault.given_up
        row.busy_since = fault.busy_since
        db.flush()

    def due(
        self, db: Session, scope: TenantScope, now: datetime, limit: int
    ) -> Sequence[Fault]:
        rows = db.scalars(
            select(FlowFault)
            .where(
                FlowFault.tenant_id == scope.tenant_id,
                FlowFault.given_up.is_(False),
                FlowFault.next_try_at <= now,
            )
            .order_by(FlowFault.next_try_at, FlowFault.key)
            .limit(limit)
        )
        return [
            Fault(
                kind=r.kind,
                subject_id=r.subject_id,
                key=r.key,
                code=r.code,
                attempts=r.attempts,
                next_try_at=r.next_try_at,
                payload=dict(r.payload),
                given_up=r.given_up,
                busy_since=r.busy_since,
            )
            for r in rows
        ]

    def settle(self, db: Session, scope: TenantScope, key: str) -> None:
        db.execute(
            delete(FlowFault).where(
                FlowFault.tenant_id == scope.tenant_id, FlowFault.key == key
            )
        )

    def earliest_retry(self, db: Session, scope: TenantScope) -> datetime | None:
        return db.scalar(
            select(func.min(FlowFault.next_try_at)).where(
                FlowFault.tenant_id == scope.tenant_id, FlowFault.given_up.is_(False)
            )
        )


class StandardFlow(TicketFlow):
    """Gives an organisation its ticket clock policy before the first use. No
    target comes with it: a deadline runs once a category has hours."""

    def ensure(self, db: Session, scope: TenantScope) -> None:
        cfg = self.config
        if find_policy(db, scope=scope, code=cfg.clock_policy_code) is not None:
            return
        save_policy(
            db,
            scope=scope,
            command=SavePolicy(
                cfg.clock_policy_code,
                _POLICY_NAME,
                cfg.subject_type,
                retarget_on_change=True,
            ),
            expected_version=None,
        )
        # a ticket with no category waits for the customer without counting
        policy = find_policy(db, scope=scope, code=cfg.clock_policy_code)
        if policy is not None:
            set_stops(
                db,
                scope=scope,
                policy_id=policy.policy_id,
                stops={"waiting_on_customer": True},
            )
        # the starting order of words, once; an administrator's stays
        set_severities(db, scope=scope, words=STARTING_SEVERITIES)

    def changed(self, db: Session, scope: TenantScope, change: TicketChange) -> None:
        if not change.quiet:
            self.ensure(db, scope)
        super().changed(db, scope, change)

    def saved(self, db: Session, scope: TenantScope, event: CategorySaved) -> None:
        self.ensure(db, scope)
        super().saved(db, scope, event)


_log = logging.getLogger(__name__)
_installed: list[StandardFlow] = INSTALLED
_asked: list[FlowConfig] = ASKED


def _ticket_case(db: Session, tenant_id: UUID, reference: str) -> Case | None:
    """The flow cancels a finished ticket's escalations; a finished one is said
    not to be open all the same, so nothing is told of it."""
    ticket = ticket_held(db, tenant_id, UUID(reference))
    if ticket is None:
        return None
    team = ticket.assigned_team_id
    return Case(
        number=ticket.number,
        open=class_of(ticket.status) not in FINISHED_CLASSES,
        people=(ticket.assigned_to_id,) if ticket.assigned_to_id else (),
        team=(("workforce.team", team),) if team else (),
        leaders=(("workforce.team_lead", team),) if team else (),
    )


def offer_escalations(cfg: FlowConfig) -> None:
    """On the Escalations page: without a rule a missed time reaches nobody."""
    for trigger in (
        cfg.created_trigger,
        cfg.status_trigger,
        cfg.at_risk_trigger,
        cfg.late_trigger,
    ):
        raised_by_events(cfg.subject_type, trigger)


def install(config: FlowConfig | None = None) -> None:
    """Once, where the app is composed, after the ticket ports. Run again it
    connects what is missing and adds nothing twice.

    Everything that can fail comes first: a start that stops half way has set
    nothing, and the job tries it again."""
    cfg = config or FlowConfig()
    _asked[:] = [cfg]
    _installed.clear()
    flow = StandardFlow(
        cfg,
        FlowPorts(
            assignment=AssignmentPorts(WorkforceCandidates(), _Loads()),
            facts=_Customer(),
            wake=_Wake(),
            participants=_Nobody(),
            faults=StoredFaults(),
        ),
    )
    ports = ticketing_ports()
    obligations = ObligationPorts(events=_Events())
    escalations = EscalationPorts(events=_Events())
    kind = subject_kind(
        cfg.subject_type,
        priorities=("low", "medium", "high", "urgent"),
        roles=ports.roles,
    )
    bundle = replace(
        ports,
        people=ports.people
        if isinstance(ports.people, _WithTeams)
        else _WithTeams(ports.people),
        observers=(
            *(o for o in ports.observers if not isinstance(o, StandardFlow)),
            flow,
        ),
        categories=flow,
        due=flow,
    )
    # Workforce holds the rules; tickets only ask. Its switch starts off. It
    # checks before it keeps, so it goes before the plain settings.
    register_subject_kinds(kind)
    bind_loads(cfg.subject_type, _Loads())
    install_obligation_ports(obligations)
    install_escalation_ports(escalations)
    install_cases(cfg.subject_type, _ticket_case)
    offer_escalations(cfg)
    calendar.install()
    bind_confirmation_mail(send_link)
    bind_working_hours(calendar.hours_between)
    install_ticketing_ports(bundle)
    _installed[:] = [flow]


def run_due_job(sessions: Any, scope: object, context: Any) -> JobOutcome:
    """The timed part, one organisation at a time."""
    tenant_id = context.tenant_id
    if tenant_id is None:
        raise ValueError("an organisation's job without its organisation")
    if not _installed and _asked:
        try:
            install(_asked[0])  # finishes a setup that stopped half way
        except Exception:
            _log.error("ticket follow-ups are only half set up", exc_info=True)
    if not _installed:
        _log.warning("no ticket flow is set up: no deadline or follow-up runs")
        return JobOutcome(counters={"no_flow": 1})
    # hours set for a day that has come, before anything is timed by them; each
    # category by itself, so one that can't be told stops nothing else
    with sessions.transaction() as db:
        due = due_categories(db, scope=TenantScope(tenant_id), now=datetime.now(UTC))
    for category_id in due:
        try:
            with sessions.transaction() as db:
                tell_due_hours(
                    db,
                    scope=TenantScope(tenant_id),
                    now=datetime.now(UTC),
                    category_id=category_id,
                )
        except Exception:
            _log.error("a category's hours could not be applied", exc_info=True)
    with sessions.transaction() as db:
        ran = run_due(
            _installed[0], db, scope=TenantScope(tenant_id), now=datetime.now(UTC)
        )
    return JobOutcome(
        counters={
            "late": ran.clocks_late,
            "warned": ran.clocks_warned,
            "retried": ran.retried,
            "given_up": ran.given_up,
        }
    )


__all__ = ["StandardFlow", "StoredFaults", "install", "run_due_job"]
