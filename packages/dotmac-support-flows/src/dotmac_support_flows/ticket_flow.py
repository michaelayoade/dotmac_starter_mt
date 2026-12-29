"""One observer for a ticket's saves, and the fixed order of what follows.

``TicketFlow.changed`` runs inside ticketing's own save (same transaction, no
commit, rollback or connection of its own). Order of what it does, and of the
rows it takes (``LOCK_ORDER``):

* the ticket's clock rows are locked first, in every save (a new ticket has
  none, and the same statement still runs, so the order is one order);
* an existing ticket: its clocks follow the change, then the assignment rules
  decide (the turn row is taken), then the clock is retargeted if the policy
  says so (already held);
* a new ticket: the rules decide first, then the clocks start from the team
  the rules chose;
* then escalations, then the rating request, then the wake.

Rules and clocks are *hard*: a fault there fails the whole save, never hidden.
Escalations and the rating request are *soft*: each runs in its own savepoint,
and if it fails the ticket change is kept and a ``Fault`` is recorded in the
same transaction for ``run_due`` to retry.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from dotmac_kernel import rating_road
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.transactions import conflict_savepoint
from dotmac_operational_escalations import (
    EscalationEvent,
    cancel_for_subject,
    raise_for_event,
)
from dotmac_response_obligations import (
    CategorySelection,
    ClockFacts,
    ClockView,
    EscalationRequested,
    ObligationKind,
    ObservationKind,
    SetTarget,
    Subject,
    apply_stop,
    cancel_clock,
    change_due,
    clear_due,
    clock_select,
    clocks_for,
    find_policy,
    finish_clock,
    lock_clocks,
    next_check,
    retarget,
    retire_target,
    set_target,
    start_clock,
    start_clock_in_retrospect,
    start_round,
    stop_code,
)
from dotmac_surveys import (
    AskRating,
    RatingFacts,
    RatingSubject,
    ask_rating,
    rated_ends,
    rating_for,
    withdraw_rating,
)
from dotmac_ticketing import (
    CategorySaved,
    ChosenByPerson,
    Status,
    TicketActor,
    TicketChange,
    TicketNotAssignable,
    clock_stops,
    linked,
    note_retimed,
    waiting_tickets,
)
from dotmac_ticketing import (
    assign as core_assign,
)
from dotmac_ticketing import (
    category_path as core_category_path,
)
from dotmac_ticketing import (
    get_ticket as core_get_ticket,
)
from dotmac_ticketing import (
    lock_tickets as core_lock_tickets,
)
from dotmac_ticketing import (
    people_on as core_people_on,
)
from dotmac_ticketing import (
    set_roles as core_set_roles,
)
from dotmac_workforce import (
    CHOSEN_TEAM,
    PersonRole,
    RecordOutcome,
    RuleRequest,
)
from dotmac_workforce import (
    propose as core_propose,
)
from dotmac_workforce import (
    record_outcome as core_record_outcome,
)
from dotmac_workforce import (
    settings as core_settings,
)
from dotmac_workforce import (
    should_rerun as core_should_rerun,
)
from sqlalchemy import Select, select
from sqlalchemy.orm import Session

from dotmac_support_flows.contracts import (
    Fault,
    FlowConfig,
    FlowMisconfigured,
    FlowPorts,
    TicketFacts,
    category_of,
    round_of,
    rule_facts,
    subcategory_of,
)

#: ticketing's ``Holds``: does the viewer hold this permission.
Holds = Callable[[str], bool]

FINISHED_CLASSES = {"resolved", "closed", "cancelled"}
_REOPENABLE = {"resolved", "closed"}
#: A clock starts a new round when the ticket comes back from any of these.
_CLOCK_REOPENABLE = {"resolved", "closed", "cancelled"}

Payload = Mapping[str, str | int | bool | None]
#: One outcome line to write: the role (``CHOSEN_TEAM`` for a team), the person
#: or team, and what happened.
Line = tuple[str, UUID, str]


def class_of(status: str) -> str:
    return Status(status).lifecycle_class.value


def _never(_: str) -> bool:
    return False


class TicketFlow:
    """Implements ticketing's ``ChangePort``."""

    def __init__(
        self, config: FlowConfig, ports: FlowPorts, *, holds: Holds = _never
    ) -> None:
        self.config = config
        self.ports = ports
        self.holds = holds

    # ── the one entry ───────────────────────────────────────────────────────

    def changed(self, db: Session, scope: TenantScope, change: TicketChange) -> None:
        if change.quiet:
            return
        cfg = self.config
        facts = self._read(db, scope, change.ticket_id)
        subject = Subject(cfg.subject_type, str(change.ticket_id))
        requests: list[EscalationRequested] = []
        created = change.created

        self._lock_clocks(db, scope, subject)  # always first: one order everywhere
        if created:
            facts = self._rules(db, scope, change, facts)
            requests += self._clock_start(db, scope, change, facts, subject)
        else:
            requests += self._clock_follow(db, scope, change, facts, subject)
            if change.actor.kind != "rule":
                new = self._rules(db, scope, change, facts)
                if new is not facts:
                    facts = new
            requests += self._clock_retarget(db, scope, change, facts, subject)

        for request in requests:
            cfg.escalation_word(request.severity)  # untranslated: fail the save
        cfg.escalation_word(facts.priority)

        self._escalations(db, scope, change, facts, requests)
        self._rating(db, scope, change, facts)
        self.ports.wake.wake_at(db, scope, "clocks", self.wake_time(db, scope))

    def binned(
        self, db: Session, scope: TenantScope, ticket_id: UUID, at: datetime
    ) -> None:
        """A deleted ticket asks its customer nothing more."""
        withdraw_rating(
            db,
            scope=scope,
            subject_type=self.config.subject_type,
            subject_id=str(ticket_id),
            at=at,
        )

    def wake_time(self, db: Session, scope: TenantScope) -> datetime | None:
        """When the next timed pass is needed: the sooner of the clocks' next
        check and the earliest failed part still waiting for its retry."""
        times = [
            t
            for t in (
                next_check(db, scope=scope),
                self.ports.faults.earliest_retry(db, scope),
            )
            if t is not None
        ]
        return min(times) if times else None

    # ── step 1: assignment rules (hard) ─────────────────────────────────────

    def rerun_rules(
        self, db: Session, scope: TenantScope, ticket_id: UUID, at: datetime
    ) -> bool:
        """The application asks for the assignment rules again (today's "auto
        assign" request), whatever changed. True when a team or person was set.
        Runs inside the caller's save; the lock order is the same."""
        self._lock_ticket(db, scope, ticket_id)  # the ticket row first, as a save does
        facts = self._read(db, scope, ticket_id)
        self._lock_clocks(db, scope, Subject(self.config.subject_type, str(ticket_id)))
        change = TicketChange(
            ticket_id=ticket_id,
            at=at,
            actor=TicketActor("system", ref=self.config.rule_actor_ref),
            version=facts.version,
            command="rules",
        )
        after = self._rules(db, scope, change, facts, force=True)
        return after is not facts

    def _restop(self, db: Session, scope: TenantScope, category_id: UUID) -> None:
        """A change of the category's ticks reaches the tickets that wait now,
        from this moment, not back in time. Saying it again changes nothing."""
        cfg = self.config
        now = datetime.now(UTC)
        for ticket_id, status, reason in waiting_tickets(
            db, scope=scope, category_id=category_id
        ):
            self._lock_ticket(db, scope, ticket_id)
            subject = Subject(cfg.subject_type, str(ticket_id))
            self._lock_clocks(db, scope, subject)
            requests = _requests(
                apply_stop(
                    db,
                    scope=scope,
                    subject=subject,
                    code=stop_code(status, reason),
                    at=now,
                    actor_reference=cfg.rule_actor_ref,
                    kind=ObligationKind.RESOLUTION,  # not the first answer
                    stops_over=clock_stops(db, scope=scope, ticket_id=ticket_id),
                )
            )
            if not requests:
                continue
            facts = self._read(db, scope, ticket_id)
            change = TicketChange(
                ticket_id=ticket_id,
                at=now,
                actor=TicketActor("system", ref=cfg.rule_actor_ref),
                version=facts.version,
                command="rules",
            )
            self._escalations(db, scope, change, facts, requests)

    # ── the category port: a category's hours become clock targets ──────────

    def saved(self, db: Session, scope: TenantScope, event: CategorySaved) -> None:
        # ``event`` is ticketing's CategorySaved (not in its public names yet).
        """Ticketing tells this when a category is added, changed or retired. Its
        hours are stored once, as targets of the clock policy, matched on the
        category's code (``category`` for a top level, ``subcategory`` for a
        second level). Hours left empty or a retired category retire the
        target; clocks that already run keep what they were promised."""
        cfg = self.config
        policy = find_policy(db, scope=scope, code=cfg.clock_policy_code)
        if policy is None:
            raise FlowMisconfigured(f"no clock policy {cfg.clock_policy_code!r}")
        self._restop(db, scope, event.category_id)
        match = "subcategory" if event.parent_code else "category"
        own = event.priority
        live = event.active and event.change != "retired"
        said = event.hours_said or not (
            event.response_hours is None and event.resolution_hours is None
        )
        if live and not said:
            return  # nothing was said about hours: the targets stay
        for kind, hours in (
            (ObligationKind.FIRST_RESPONSE, event.response_hours),
            (ObligationKind.RESOLUTION, event.resolution_hours),
        ):
            if kind is ObligationKind.FIRST_RESPONSE and not cfg.first_response:
                continue
            # 0 for one priority: nothing is promised, and the category's own
            # hours don't stand in; left out, they do
            nothing = bool(live and own and hours == 0)
            command = SetTarget(
                policy_id=policy.policy_id,
                kind=kind,
                no_target=nothing,
                target_seconds=hours * 3600 if live and hours else None,
                match_kind=match,
                list_code=cfg.category_list_code + ("_priority" if own else ""),
                match_ref=f"{event.code}:{own}" if own else event.code,
            )
            if live and (hours or nothing):
                set_target(db, scope=scope, command=command)
            else:
                retire_target(db, scope=scope, command=command)

    def _rules(
        self,
        db: Session,
        scope: TenantScope,
        change: TicketChange,
        facts: TicketFacts,
        *,
        force: bool = False,
    ) -> TicketFacts:
        cfg = self.config
        assignment = self.ports.assignment
        if assignment is None or change.actor.kind == "rule":
            return facts  # a rule's own change is not judged again
        settings = core_settings(db, scope=scope, subject_type=cfg.subject_type)
        if not settings.enabled:
            return facts
        if not force and not change.created:
            if cfg.rerun_mode == "facts":
                if not core_should_rerun(settings, _changed_fact_names(change)):
                    return facts  # rules run only on a changed fact
            elif not _is_staff_update(change):
                return facts  # a reply, a confirmation or a hand-set team
        request = RuleRequest(
            subject_type=cfg.subject_type,
            subject_reference=str(facts.ticket_id),
            facts=rule_facts(
                facts,
                place_levels=cfg.place_levels,
                place_levels_kept=cfg.place_levels_kept,
            ),
            current_team_id=facts.team_id,
            current_people=(
                (PersonRole(cfg.assignee_role, facts.person_id),)
                if facts.person_id
                else ()
            ),
            chosen_by_person=facts.chosen_by_person,
            at=change.at,
            actor_reference=cfg.rule_actor_ref,
        )
        outcome = core_propose(db, scope=scope, request=request, ports=assignment)
        person = next(
            (p.person_id for p in outcome.people if p.role == cfg.assignee_role), None
        )
        others = [
            (p.role, p.person_id) for p in outcome.people if p.role != cfg.assignee_role
        ]
        cleared = [r for r in outcome.clear_roles if r != cfg.assignee_role]
        version = facts.version
        lines: list[Line] = []  # what really happened to each person in each role
        if others or cleared:
            version = self._apply_roles(
                db, scope, facts, others, cleared, version=version, lines=lines
            )
        team = outcome.team_id
        drop = person is None and cfg.assignee_role in outcome.clear_roles
        drop = drop and facts.person_id is not None
        moved = bool(others or cleared)
        if (team is None and person is None and not drop) or (
            team == facts.team_id and not drop and person in (None, facts.person_id)
        ):
            self._say(db, scope, outcome.decision_id, lines, change.at)
            return self._read(db, scope, facts.ticket_id) if moved else facts
        self._apply_assignment(
            db, scope, facts, team, person, version, drop=drop, lines=lines
        )
        self._say(db, scope, outcome.decision_id, lines, change.at)
        return self._read(db, scope, facts.ticket_id)

    def _say(
        self,
        db: Session,
        scope: TenantScope,
        decision_id: UUID | None,
        lines: list[Line],
        at: datetime,
    ) -> None:
        """One outcome line per person and role the decision named, in the same
        save, on the decision that named them (the id ``propose`` returned), so
        the decision shows what really happened (put on, skipped, kept)."""
        if not lines or decision_id is None:
            return
        for role, subject_id, code in lines:
            about_team = role == CHOSEN_TEAM  # a team line names the team
            core_record_outcome(
                db,
                scope=scope,
                command=RecordOutcome(
                    decision_id,
                    None if about_team else subject_id,
                    code,
                    at,
                    team_id=subject_id if about_team else None,
                ),
                key=f"flow:{decision_id}:{role}:{subject_id}",
            )

    def _try_roles(
        self,
        db: Session,
        scope: TenantScope,
        facts: TicketFacts,
        wanted: list[tuple[str, UUID]],
        version: int,
    ) -> str:
        """Set the roles in one command; what happened, as an outcome code."""
        try:
            with conflict_savepoint(db):
                core_set_roles(
                    db,
                    scope=scope,
                    actor=TicketActor("rule", ref=self.config.rule_actor_ref),
                    holds=self.holds,
                    ticket_id=facts.ticket_id,
                    expected_version=version,
                    roles=[PersonRole(r, p) for r, p in wanted],
                )
        except ChosenByPerson:
            return "kept_chosen"  # kept as chosen
        except TicketNotAssignable:
            return "skipped_not_assignable"  # the person cannot be put on it
        return "assigned"

    def _apply_roles(
        self,
        db: Session,
        scope: TenantScope,
        facts: TicketFacts,
        others: list[tuple[str, UUID]],
        cleared: list[str],
        *,
        version: int,
        lines: list[Line],
    ) -> int:
        """The roles other than the assignee. A refusal because a person chose
        something is not an error for the person who saved: the roles stay as
        they are and the rest of the rule goes on. If the whole set is refused
        the people are tried one by one, so one barred person never costs a
        good one its place."""
        now = core_people_on(db, scope=scope, ticket_ids=[facts.ticket_id])
        have = [(r.role, r.person_id) for r in now.get(facts.ticket_id, ())]
        base = [pair for pair in have if pair[0] not in cleared]
        wanted = base + [pair for pair in others if pair not in base]
        code = self._try_roles(db, scope, facts, wanted, version)
        if code == "assigned":
            lines += [(r, p, code) for r, p in others]
            return self._read(db, scope, facts.ticket_id).version
        if len(others) <= 1:
            lines += [(r, p, code) for r, p in others]
            return version
        current = list(base)
        for pair in others:
            if pair in current:
                lines.append((pair[0], pair[1], "assigned"))
                continue
            version = self._read(db, scope, facts.ticket_id).version
            result = self._try_roles(db, scope, facts, [*current, pair], version)
            if result == "assigned":
                current.append(pair)
            lines.append((pair[0], pair[1], result))
        if current == base and base != have:
            # nothing could be put on, but the roles the rule empties still go
            version = self._read(db, scope, facts.ticket_id).version
            self._try_roles(db, scope, facts, base, version)
        return self._read(db, scope, facts.ticket_id).version

    def _apply_assignment(
        self,
        db: Session,
        scope: TenantScope,
        facts: TicketFacts,
        team: UUID | None,
        person: UUID | None,
        version: int,
        *,
        drop: bool = False,
        lines: list[Line],
    ) -> None:
        """The assignee and the team. If the module refuses the person because a
        person chose the assignee, the team is still applied and the person is
        kept; it never stops the save."""
        actor = TicketActor("rule", ref=self.config.rule_actor_ref)
        role = self.config.assignee_role
        kwargs: dict[str, object] = {}
        if team is not None:
            kwargs["team_id"] = team
        if drop:
            attempts = [None]  # a rule's own pick is emptied by the rule
        else:
            attempts = [person if person is not None else facts.person_id]
        if attempts[0] != facts.person_id:
            attempts.append(facts.person_id)  # the person stays, the team goes on
        person_code: str | None = None  # the person's refusal, said once known
        for assignee in attempts:
            if assignee == facts.person_id and not kwargs:
                break
            # the last try keeps the person already there, so a refusal in it is
            # the team's
            own = assignee != facts.person_id
            try:
                with conflict_savepoint(db):
                    core_assign(
                        db,
                        scope=scope,
                        actor=actor,
                        holds=self.holds,
                        ticket_id=facts.ticket_id,
                        expected_version=version,
                        assignee_id=assignee,
                        source="rule",
                        **kwargs,  # type: ignore[arg-type]
                    )
            except (ChosenByPerson, TicketNotAssignable) as exc:
                code = (
                    "kept_chosen"
                    if isinstance(exc, ChosenByPerson)
                    else "skipped_not_assignable"
                )
                if own:  # the person's try (the team may have been the cause)
                    if person is not None and assignee == person:
                        person_code = code
                    continue
                # the team alone was refused
                lines.append(
                    (
                        CHOSEN_TEAM,
                        team,  # type: ignore[arg-type]
                        "team_kept_chosen"
                        if isinstance(exc, ChosenByPerson)
                        else "team_refused",
                    )
                )
                if person_code is not None:
                    lines.append((role, person, "not_applied"))  # type: ignore[arg-type]
                    person_code = None
                break
            if person is not None and assignee == person:
                lines.append((role, person, "assigned"))
            break
        if person_code is not None and person is not None:
            lines.append((role, person, person_code))

    def _read(self, db: Session, scope: TenantScope, ticket_id: UUID) -> TicketFacts:
        """The ticket as it is now, from its own row and category path, with
        what only the application knows added. Who chose what is read from the
        sources the module keeps, so a rule never tries to replace it."""
        row = core_get_ticket(db, scope=scope, ticket_id=ticket_id, required=False)
        if row is None:
            raise FlowMisconfigured("the ticket is not in this tenant")
        cfg = self.config
        chosen: set[str] = set()
        if row.assigned_to_id is not None and row.assignee_source != "rule":
            chosen.add(cfg.assignee_role)
        if row.assigned_team_id is not None and row.team_source == "chosen":
            chosen.add(CHOSEN_TEAM)
        # a role a rule set may be replaced by a later rule; one a person (or an
        # import) set may not
        held = core_people_on(db, scope=scope, ticket_ids=[ticket_id])
        chosen |= {r.role for r in held.get(ticket_id, ()) if r.source != "rule"}
        app = self.ports.facts.app_facts_of(db, scope, ticket_id)
        return TicketFacts(
            ticket_id=row.id,
            version=row.version,
            status=row.status,
            reason=row.status_reason,
            priority=row.priority,
            team_id=row.assigned_team_id,
            person_id=row.assigned_to_id,
            category_path=core_category_path(
                db, scope=scope, category_id=row.category_id
            ),
            channel=row.channel,
            due_at=self.due_of(db, scope, [ticket_id]).get(ticket_id),
            requester_ref=app.requester_ref,
            requester_label=app.requester_label,
            closes=row.close_count,
            chosen_by_person=frozenset(chosen),
            tags=tuple(row.tags or ()),
            extra_facts={"place": app.place} if app.place else {},
        )

    # ── step 2: clocks (hard) ───────────────────────────────────────────────

    def _lock_ticket(
        self,
        db: Session,
        scope: TenantScope,
        ticket_id: UUID,
        *,
        skip_locked: bool = False,
    ) -> bool:
        """Take the ticket row, as every save does before anything else. With
        ``skip_locked`` a row another save holds is not waited for: False says so
        and the caller leaves the work for its next run."""
        return ticket_id in core_lock_tickets(
            db, scope=scope, ticket_ids=(ticket_id,), skip_locked=skip_locked
        )

    def _lock_clocks(self, db: Session, scope: TenantScope, subject: Subject) -> None:
        """Take the ticket's clock rows first, before the assignment turn, so
        the order is the same whichever part of the save needs them. A ticket
        with no clock locks nothing."""
        lock_clocks(db, scope=scope, subject=subject)

    def _clock_facts(
        self, facts: TicketFacts, *, typed_due: bool = False
    ) -> ClockFacts:
        cfg = self.config
        category = category_of(facts.category_path)
        selections: tuple[CategorySelection, ...] = ()
        if category:
            sub = subcategory_of(facts.category_path)
            # the priority's own hours first, then the category's
            selections = (
                CategorySelection(
                    f"{cfg.category_list_code}_priority",
                    f"{category}:{facts.priority}",
                    f"{sub}:{facts.priority}" if sub else None,
                ),
                CategorySelection(cfg.category_list_code, category, sub),
            )
        return ClockFacts(
            priority=facts.priority,
            team=str(facts.team_id) if facts.team_id else None,
            categories=selections,
            due_at=facts.due_at if typed_due else None,
        )

    def _clock_start(
        self,
        db: Session,
        scope: TenantScope,
        change: TicketChange,
        facts: TicketFacts,
        subject: Subject,
    ) -> list[EscalationRequested]:
        cfg = self.config
        out: list[EscalationRequested] = []
        typed = _typed_due(change)
        if typed is not None:
            facts = replace(facts, due_at=typed)
        kinds = [ObligationKind.RESOLUTION]
        if cfg.first_response:
            kinds.insert(0, ObligationKind.FIRST_RESPONSE)
        for kind in kinds:
            view = start_clock(
                db,
                scope=scope,
                command=_start_command(
                    cfg,
                    facts,
                    subject,
                    kind,
                    change.at,
                    self._clock_facts(facts, typed_due=typed is not None),
                ),
            )
            out += _requests(view)
        return out

    # ── ticketing's ``DuePort``: the clock owns the due date ────────────────

    def can_hold(self, db: Session, scope: TenantScope) -> bool:
        policy = find_policy(db, scope=scope, code=self.config.clock_policy_code)
        return policy is not None and policy.active

    def due_of(
        self, db: Session, scope: TenantScope, ticket_ids: Sequence[UUID]
    ) -> Mapping[UUID, datetime]:
        subjects = {
            Subject(self.config.subject_type, str(one)): one for one in ticket_ids
        }
        clocks = clocks_for(db, scope=scope, subjects=list(subjects))
        return {
            subjects[subject]: clock.due_at
            for subject, clock in clocks.items()
            if clock.due_at is not None
        }

    def paused_since(
        self, db: Session, scope: TenantScope, ticket_ids: Sequence[UUID]
    ) -> Mapping[UUID, datetime]:
        subjects = {
            Subject(self.config.subject_type, str(one)): one for one in ticket_ids
        }
        clocks = clocks_for(db, scope=scope, subjects=list(subjects))
        return {
            subjects[subject]: clock.paused_at
            for subject, clock in clocks.items()
            if clock.paused_at is not None
        }

    def due_before(self, scope: TenantScope, moment: datetime) -> Select[Any]:
        clocks = clock_select(self.config.subject_type).subquery()
        return select(clocks.c.subject_reference).where(
            clocks.c.tenant_id == scope.tenant_id, clocks.c.due_at < moment
        )

    def move_due(
        self,
        db: Session,
        scope: TenantScope,
        ticket_id: UUID,
        due_at: datetime | None,
        at: datetime,
    ) -> None:
        facts = self._read(db, scope, ticket_id)
        if class_of(facts.status) in FINISHED_CLASSES or not self.can_hold(db, scope):
            return
        cfg = self.config
        subject = Subject(cfg.subject_type, str(ticket_id))
        if not clocks_for(db, scope=scope, subjects=[subject]):
            if due_at is not None:
                self.adopt_due_date(db, scope, ticket_id, at)
        elif due_at is None:
            clear_due(
                db,
                scope=scope,
                subject=subject,
                kind=ObligationKind.RESOLUTION,
                facts=self._clock_facts(facts),
                at=at,
            )
        else:
            change_due(
                db,
                scope=scope,
                subject=subject,
                kind=ObligationKind.RESOLUTION,
                due_at=due_at,
                at=at,
                actor_reference="import",
                policy_code=cfg.clock_policy_code,
                quiet_if_passed=True,
            )

    def adopt_due_date(
        self, db: Session, scope: TenantScope, ticket_id: UUID, now: datetime
    ) -> bool:
        """Give a running ticket that has a due date and no resolution clock one
        with that same date. What has already passed is marked, never sent. The
        caller holds the ticket row."""
        row = core_get_ticket(db, scope=scope, ticket_id=ticket_id, required=False)
        if row is None:
            return False
        # the column is the history the clock is made from
        facts = replace(self._read(db, scope, ticket_id), due_at=row.due_at)
        cfg = self.config
        if facts.due_at is None or class_of(facts.status) in FINISHED_CLASSES:
            return False
        policy = find_policy(db, scope=scope, code=cfg.clock_policy_code)
        if policy is None or not policy.active:
            return False
        subject = Subject(cfg.subject_type, str(ticket_id))
        if clocks_for(db, scope=scope, subjects=[subject]):
            return False
        view = start_clock_in_retrospect(
            db,
            scope=scope,
            command=_start_command(
                cfg,
                facts,
                subject,
                ObligationKind.RESOLUTION,
                now,
                self._clock_facts(facts, typed_due=True),
            ),
            now=now,
        )
        if view is None:
            return False
        apply_stop(
            db,
            scope=scope,
            subject=subject,
            code=stop_code(facts.status, facts.reason),
            at=now,
            actor_reference="upgrade",
            kind=ObligationKind.RESOLUTION,  # not the first answer
            stops_over=clock_stops(
                db, scope=scope, ticket_id=UUID(subject.subject_reference)
            ),
        )
        return True

    def _clock_follow(
        self,
        db: Session,
        scope: TenantScope,
        change: TicketChange,
        facts: TicketFacts,
        subject: Subject,
    ) -> list[EscalationRequested]:
        cfg = self.config
        out: list[EscalationRequested] = []
        at = change.at
        who = _actor_ref(change.actor)
        if (
            change.reply is not None
            and not change.reply.is_internal
            and change.actor.kind == "staff"
            and cfg.first_response
        ):
            out += _requests(
                finish_clock(
                    db,
                    scope=scope,
                    subject=subject,
                    kind=ObligationKind.FIRST_RESPONSE,
                    at=at,
                    reason="first reply",
                    facts=self._clock_facts(facts),
                )
            )
        if change.status is not None or change.reason is not None:
            before = change.status.before if change.status else facts.status
            after = facts.status
            cls = class_of(after)
            if after in ("cancelled", "merged"):
                for kind in ObligationKind:
                    out += _requests(
                        cancel_clock(
                            db,
                            scope=scope,
                            subject=subject,
                            kind=kind,
                            at=at,
                            reason=after,
                            facts=self._clock_facts(facts),
                        )
                    )
            elif cls in ("resolved", "closed"):
                out += _requests(
                    finish_clock(
                        db,
                        scope=scope,
                        subject=subject,
                        kind=ObligationKind.RESOLUTION,
                        at=at,
                        reason=after,
                        facts=self._clock_facts(facts),
                    )
                )
            elif before is not None and class_of(before) in _CLOCK_REOPENABLE:
                out += _requests(
                    start_round(
                        db,
                        scope=scope,
                        subject=subject,
                        kind=ObligationKind.RESOLUTION,
                        at=at,
                        facts=self._clock_facts(facts),
                    )
                )
            else:
                out += _requests(
                    apply_stop(
                        db,
                        scope=scope,
                        subject=subject,
                        code=stop_code(after, facts.reason),
                        at=at,
                        actor_reference=who,
                        kind=ObligationKind.RESOLUTION,  # not the first answer
                        stops_over=clock_stops(
                            db, scope=scope, ticket_id=change.ticket_id
                        ),
                    )
                )
        elif change.category and class_of(facts.status) not in FINISHED_CLASSES:
            # the new category may stop the clock where the old one did not
            out += _requests(
                apply_stop(
                    db,
                    scope=scope,
                    subject=subject,
                    code=stop_code(facts.status, facts.reason),
                    at=at,
                    actor_reference=who,
                    kind=ObligationKind.RESOLUTION,  # not the first answer
                    stops_over=clock_stops(db, scope=scope, ticket_id=change.ticket_id),
                )
            )
        if change.due_at is not None:
            typed = _typed_due(change)
            if typed is not None:
                out += _requests(
                    change_due(
                        db,
                        scope=scope,
                        subject=subject,
                        kind=ObligationKind.RESOLUTION,
                        due_at=typed,
                        at=at,
                        actor_reference=who,
                        policy_code=cfg.clock_policy_code,
                    )
                )
            else:
                out += _requests(
                    clear_due(
                        db,
                        scope=scope,
                        subject=subject,
                        kind=ObligationKind.RESOLUTION,
                        facts=self._clock_facts(facts),
                        at=at,
                    )
                )
        return out

    def _clock_retarget(
        self,
        db: Session,
        scope: TenantScope,
        change: TicketChange,
        facts: TicketFacts,
        subject: Subject,
    ) -> list[EscalationRequested]:
        cfg = self.config
        if not (change.priority or change.category or change.team):
            return []
        if class_of(facts.status) in FINISHED_CLASSES:
            return []
        policy = find_policy(db, scope=scope, code=cfg.clock_policy_code)
        if policy is None or not policy.retarget_on_change:
            return []
        out: list[EscalationRequested] = []
        moved = []
        for kind, field in (
            (ObligationKind.RESOLUTION, "due_at"),
            (ObligationKind.FIRST_RESPONSE, "response_due_at"),
        ):
            held = clocks_for(db, scope=scope, subjects=[subject], kind=kind)
            before = held[subject].due_at if subject in held else None
            view = retarget(
                db,
                scope=scope,
                subject=subject,
                kind=kind,
                facts=self._clock_facts(facts),
                at=change.at,
            )
            out += _requests(view)
            if view is not None and view.due_at != before:
                moved.append((field, before, view.due_at))
        if moved:  # never re-timed without saying so
            note_retimed(
                db,
                scope=scope,
                ticket_id=change.ticket_id,
                actor=change.actor,
                version=facts.version,
                moved=moved,
                at=change.at,
            )
        return out

    # ── step 3: escalations (soft) ──────────────────────────────────────────

    def _escalations(
        self,
        db: Session,
        scope: TenantScope,
        change: TicketChange,
        facts: TicketFacts,
        requests: list[EscalationRequested],
    ) -> None:
        cfg = self.config
        at = change.at.isoformat()
        base: dict[str, str | int | bool | None] = {
            "subject_id": str(facts.ticket_id),
            "at": at,
            "round": round_of(facts),
            "state": facts.status,
        }
        parts: list[tuple[str, Payload]] = []
        last: list[tuple[str, Payload]] = []  # the cancel goes after every raise
        cls = class_of(facts.status)
        if change.created:
            parts.append(
                (
                    f"escalation:{facts.ticket_id}:created",
                    {
                        **base,
                        "op": "raise",
                        "trigger": cfg.created_trigger,
                        "event_key": f"{facts.ticket_id}:created",
                        "severity": cfg.escalation_word(facts.priority),
                        "c_status": facts.status,
                    },
                )
            )
        elif change.status is not None:
            if cls in FINISHED_CLASSES:
                last.append(
                    (
                        f"escalation:{facts.ticket_id}:cancel:{change.version}",
                        {**base, "op": "cancel", "reason": facts.status},
                    )
                )
            else:
                parts.append(
                    (
                        f"escalation:{facts.ticket_id}:status:{change.version}",
                        {
                            **base,
                            "op": "raise",
                            "trigger": cfg.status_trigger,
                            "event_key": f"{facts.ticket_id}:status:{change.version}",
                            "severity": cfg.escalation_word(facts.priority),
                            "c_from": change.status.before,
                            "c_to": change.status.after,
                        },
                    )
                )
        parts += self._request_parts(facts.ticket_id, change.at, requests)
        # a finished ticket keeps nothing open: what a clock told as it ended is
        # raised first and then closed with the rest
        parts += last
        for key, payload in parts:
            self._soft(
                db,
                scope,
                "escalation",
                facts.ticket_id,
                key,
                change.at,
                payload,
                lambda p=payload: run_escalation_part(db, scope, cfg, p),
            )

    def _request_parts(
        self, ticket_id: UUID, at: datetime, requests: Sequence[EscalationRequested]
    ) -> list[tuple[str, Payload]]:
        """The alerts a clock asked for. They depend on the request alone, so a
        failed one can be retried later from its stored payload."""
        cfg = self.config
        base: dict[str, str | int | bool | None] = {
            "subject_id": str(ticket_id),
            "at": at.isoformat(),
        }
        parts: list[tuple[str, Payload]] = []
        for request in requests:
            trigger = (
                cfg.late_trigger
                if request.observation is ObservationKind.BREACH
                else cfg.at_risk_trigger
            )
            parts.append(
                (
                    f"escalation:{ticket_id}:{request.dedup_key}",
                    {
                        **base,
                        "op": "raise",
                        "trigger": trigger,
                        "event_key": request.dedup_key,
                        "severity": cfg.escalation_word(request.severity),
                        "c_kind": request.kind.value,
                        "c_round": request.round,
                    },
                )
            )
        return parts

    # ── step 4: rating (soft) ───────────────────────────────────────────────

    def _rating(
        self,
        db: Session,
        scope: TenantScope,
        change: TicketChange,
        facts: TicketFacts,
    ) -> None:
        cfg = self.config
        if change.created or change.status is None:
            return
        payload: dict[str, str | int | bool | None]
        base = {
            "subject_id": str(facts.ticket_id),
            "at": change.at.isoformat(),
            "round": round_of(facts),
            "state": facts.status,
        }
        if facts.status == "closed":
            payload = {
                **base,
                "op": "ask",
                "cycle_key": f"{cfg.rating_cycle_prefix}{round_of(facts)}",
                "customer_ref": facts.requester_ref,
                "customer_label": facts.requester_label,
                "team_id": str(facts.team_id) if facts.team_id else None,
            }
            key = f"rating:{facts.ticket_id}:{payload['cycle_key']}"
        elif (
            change.status.before is not None
            and class_of(change.status.before) in _REOPENABLE
            and class_of(facts.status) in ("open", "waiting")
        ):
            payload = {**base, "op": "withdraw"}
            key = f"rating:{facts.ticket_id}:withdraw:{change.version}"
        else:
            return
        self._soft(
            db,
            scope,
            "rating",
            facts.ticket_id,
            key,
            change.at,
            payload,
            lambda: run_rating_part(db, scope, cfg, payload),
        )

    # ── a soft part: its own savepoint, a visible fault on failure ──────────

    def _soft(
        self,
        db: Session,
        scope: TenantScope,
        kind: str,
        subject_id: UUID,
        key: str,
        at: datetime,
        payload: Payload,
        run: Callable[[], object],
    ) -> None:
        try:
            with conflict_savepoint(db):
                run()
        except FlowMisconfigured:
            raise
        except Exception as exc:
            self.ports.faults.record(
                db,
                scope,
                Fault(
                    kind=kind,
                    subject_id=subject_id,
                    key=key,
                    code=type(exc).__name__,
                    attempts=1,
                    next_try_at=at + timedelta(seconds=self.config.retry_after_seconds),
                    payload=dict(payload),
                ),
            )


# ── the parts, runnable again from a recorded fault ─────────────────────────


def run_escalation_part(
    db: Session, scope: TenantScope, cfg: FlowConfig, payload: Payload
) -> None:
    at = datetime.fromisoformat(str(payload["at"]))
    subject_id = str(payload["subject_id"])
    if payload["op"] == "cancel":
        cancel_for_subject(
            db,
            scope=scope,
            subject_type=cfg.subject_type,
            subject_reference=subject_id,
            at=at,
            reason=str(payload["reason"]),
        )
        return
    context = {
        k[2:]: v for k, v in payload.items() if k.startswith("c_") and v is not None
    }
    raise_for_event(
        db,
        scope=scope,
        event=EscalationEvent(
            subject_type=cfg.subject_type,
            subject_reference=subject_id,
            trigger=str(payload["trigger"]),
            event_key=str(payload["event_key"]),
            at=at,
            severity=None
            if payload.get("severity") is None
            else str(payload["severity"]),
            context=context,
        ),
    )


def rated_in_conversation(db: Session, scope: TenantScope, ticket_id: UUID) -> bool:
    """Whether a conversation was rated in the round the ticket took it from."""
    owner = rating_road.of("conversation")
    if owner is None or owner.rated_in_round is None:
        return False
    for ref_id, linked_at, _ in db.execute(
        linked(scope.tenant_id, ticket_id, "conversation")
    ):
        subject = RatingSubject("conversation", str(ref_id))
        ends = rated_ends(db, scope=scope, subject=subject)
        if owner.rated_in_round(db, scope.tenant_id, str(ref_id), linked_at, ends):
            return True
    return False


def run_rating_part(
    db: Session, scope: TenantScope, cfg: FlowConfig, payload: Payload
) -> None:
    at = datetime.fromisoformat(str(payload["at"]))
    subject_id = str(payload["subject_id"])
    if payload["op"] == "withdraw":
        withdraw_rating(
            db, scope=scope, subject_type=cfg.subject_type, subject_id=subject_id, at=at
        )
        return
    cycle = str(payload["cycle_key"])
    latest = rating_for(
        db, scope=scope, subject=RatingSubject(cfg.subject_type, subject_id)
    )
    if latest is not None and latest.cycle_key == cycle:
        return  # this cycle was asked already; its request is the one to keep
    if rated_in_conversation(db, scope, UUID(subject_id)):
        return  # asked once in all: what they said of the conversation stands
    # an older request still open (a withdraw that failed) is withdrawn first,
    # so one close never leaves two open requests
    withdraw_rating(
        db, scope=scope, subject_type=cfg.subject_type, subject_id=subject_id, at=at
    )
    team = payload.get("team_id")
    ask_rating(
        db,
        scope=scope,
        command=AskRating(
            subject=RatingSubject(cfg.subject_type, subject_id),
            cycle_key=str(payload["cycle_key"]),
            at=at,
            finished_at=at,
            facts=RatingFacts(
                customer_ref=_opt(payload.get("customer_ref")),
                customer_label=_opt(payload.get("customer_label")),
                team_id=UUID(str(team)) if team else None,
            ),
        ),
    )


# ── small helpers ───────────────────────────────────────────────────────────


def _typed_due(change: TicketChange) -> datetime | None:
    """The due date this command was given; None where it gave or changed none."""
    said = change.due_at
    if said is None or said.after is None:
        return None
    return datetime.fromisoformat(said.after)


def _opt(value: object) -> str | None:
    return None if value is None else str(value)


def _requests(view: ClockView | None) -> list[EscalationRequested]:
    return list(view.escalations) if view is not None else []


def _actor_ref(actor: TicketActor) -> str:
    return str(actor.party_id) if actor.party_id else (actor.ref or actor.kind)


#: The commands that are an update of the ticket itself (not a conversation, not
#: a customer's answer).
_UPDATE_COMMANDS = frozenset({"edit", "move", "assign", "people"})


def _is_staff_update(change: TicketChange) -> bool:
    """Today's helpdesk: any staff update reruns the rules unless it sets the
    team itself (a person's choice of team is not judged again)."""
    return (
        change.actor.kind == "staff"
        and change.command in _UPDATE_COMMANDS
        and change.team is None
    )


def _changed_fact_names(change: TicketChange) -> list[str]:
    names = []
    for name in ("priority", "category", "channel", "status", "tags"):
        if getattr(change, name) is not None:
            names.append(name)
    return names


def _start_command(
    cfg: FlowConfig,
    facts: TicketFacts,
    subject: Subject,
    kind: ObligationKind,
    at: datetime,
    clock_facts: ClockFacts,
):  # type: ignore[no-untyped-def]
    from dotmac_response_obligations import StartClock

    return StartClock(
        policy_code=cfg.clock_policy_code,
        subject_reference=subject.subject_reference,
        kind=kind,
        started_at=at,
        dedup_key=f"{cfg.subject_type}:{subject.subject_reference}:{kind.value}:1",
        priority=facts.priority,
        facts=clock_facts,
        due_at=clock_facts.due_at,
    )


__all__ = ["TicketFlow", "run_escalation_part", "run_rating_part"]
