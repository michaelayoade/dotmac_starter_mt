"""The rule engine: pure decisions over data handed in.

No database, no ticket, no project: rules, facts, roles and subject kinds are
data. `decide` reads what it is given (rules, the team's people, their open
counts, the turn book) and returns an outcome with a trace. The commands in
`dotmac_workforce.assignment` load that data, lock the turns and record the
decision; this module only thinks.

Kept from today's Sub engine: rules ordered by priority high to low then oldest;
tickets use the first rule that gives a person or a team, otherwise the first
match; round robin takes the next person after the last one by id (the first
when the last has left); least loaded takes the fewest open, lowest id on a tie;
a limit keeps people with *at most* that many open.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Protocol
from uuid import UUID

from dotmac_workforce import conditions
from dotmac_workforce.contracts import (
    APPLY_ALL,
    CHOSEN_TEAM,
    DIRECT,
    LEAST_LOADED,
    OUTCOME_ASSIGNED,
    OUTCOME_DISABLED,
    OUTCOME_NO_CANDIDATES,
    OUTCOME_NO_RULE,
    OUTCOME_TEAM_ONLY,
    OUTCOME_UNCHANGED,
    ROUND_ROBIN,
    TEAM_ONLY,
    AssignmentSettingsView,
    Candidate,
    CandidateTrace,
    PersonRole,
    RuleRequest,
    RulesOutcome,
    RuleTrace,
    RuleView,
    SubjectKind,
)

NOT_REACHED = "not_reached"


def match(
    rule: RuleView, request: RuleRequest, kind: SubjectKind
) -> tuple[bool, str, tuple[dict[str, object], ...]]:
    """Does the rule accept the request? Every condition is judged (none is
    skipped) against the facts the kind declares. Returns the verdict, a code
    (`matched`, `subject_type` or `condition:<field_key>:<result>` for the first
    that failed) and the per-condition results in rule order."""
    if rule.subject_types and request.subject_type not in rule.subject_types:
        return False, "subject_type", ()
    declared = {f.key: f for f in kind.facts}
    ok, results = conditions.judge_all(rule.conditions, declared, request.facts)
    entries = tuple(conditions.trace_entries(rule.conditions, results))
    if ok:
        return True, "matched", entries
    first = next(e for e in entries if e["result"] != conditions.MATCHED)
    return False, f"condition:{first['field_key']}:{first['result']}", entries


def order_rules(rules: Sequence[RuleView]) -> list[RuleView]:
    """Priority high to low, then oldest, then id (so the order is total)."""
    return sorted(rules, key=lambda r: (-r.priority, r.created_at, str(r.id)))


@dataclass(frozen=True, slots=True)
class TurnState:
    last_person_id: UUID | None = None
    given: int = 0


class TurnBook(Protocol):
    """Where the round-robin position is kept. The database one locks the row
    until the transaction ends; the test one keeps changes in memory."""

    def read(self, rule_id: UUID) -> TurnState: ...

    def record(self, rule_id: UUID, state: TurnState) -> None: ...


def next_turn(
    eligible: Sequence[Candidate], turn: TurnState
) -> tuple[Candidate, TurnState]:
    """Round robin by id, `weight` turns in a row before moving on.

    Weight 1 is today's order. The last person stays while fewer than `weight`
    turns were given; otherwise the next one after them by id; the first when
    the last has left the pool."""
    ordered = sorted(eligible, key=lambda c: str(c.person_id))
    by_id = {c.person_id: c for c in ordered}
    last = turn.last_person_id
    if last is not None and last in by_id:
        current = by_id[last]
        if turn.given < current.weight:
            return current, TurnState(last, turn.given + 1)
        index = ordered.index(current)
        chosen = ordered[(index + 1) % len(ordered)]
    else:
        chosen = ordered[0]
    return chosen, TurnState(chosen.person_id, 1)


@dataclass(slots=True)
class _Working:
    """What the subject looks like while rules are applied in 'all' mode."""

    team_id: UUID | None
    held: list[PersonRole]
    chosen: frozenset[str]
    single_roles: frozenset[str]
    uncleared: frozenset[str] = frozenset()
    added: list[PersonRole] = field(default_factory=list)
    cleared: set[str] = field(default_factory=set)
    team_set: UUID | None = None

    def holders(self, role: str) -> list[UUID]:
        return [p.person_id for p in self.held if p.role == role]

    @property
    def team_locked(self) -> bool:
        """A person chose the team: no rule changes it."""
        return CHOSEN_TEAM in self.chosen

    def clearable(self) -> list[str]:
        """Roles held or added so far that a rule may empty: not a person's own
        choice and not a role the application keeps below the subject."""
        return sorted({p.role for p in self.held} - self.chosen - self.uncleared)

    def absorb(self, result: _Result) -> None:
        for role in result.clear_roles:
            self.held = [p for p in self.held if p.role != role]
            self.added = [p for p in self.added if p.role != role]
            self.cleared.add(role)
        if result.team_id is not None:
            self.team_id = result.team_id
            self.team_set = result.team_id
        for person in result.people:
            self.held.append(person)
            self.added.append(person)


@dataclass(frozen=True, slots=True)
class _Result:
    outcome: str
    why: str
    team_id: UUID | None = None
    people: tuple[PersonRole, ...] = ()
    clear_roles: tuple[str, ...] = ()
    decisive: bool = False
    candidates: tuple[CandidateTrace, ...] = ()
    notes: tuple[str, ...] = ()

    @property
    def effective(self) -> bool:
        return bool(self.people or self.clear_roles or self.team_id is not None)


def _eligibility(
    pool: Sequence[Candidate],
    *,
    limit: int | None,
    counts: Mapping[UUID, int] | None,
) -> tuple[list[Candidate], tuple[CandidateTrace, ...]]:
    kept: list[Candidate] = []
    traces: list[CandidateTrace] = []
    for c in sorted(pool, key=lambda c: str(c.person_id)):
        count = None if counts is None else counts.get(c.person_id, 0)
        excluded = None
        if not c.available:
            excluded = "unavailable"
        elif c.weight <= 0:
            excluded = "weight_zero"
        elif limit is not None and count is not None and count > limit:
            excluded = "over_limit"
        if excluded is None:
            kept.append(c)
        traces.append(
            CandidateTrace(c.person_id, c.available, c.weight, count, excluded, False)
        )
    return kept, tuple(traces)


def _mark(
    traces: Sequence[CandidateTrace], picked: set[UUID]
) -> tuple[CandidateTrace, ...]:
    return tuple(
        CandidateTrace(
            t.person_id,
            t.available,
            t.weight,
            t.open_count,
            t.excluded,
            t.person_id in picked,
        )
        for t in traces
    )


def _evaluate_inner(
    rule: RuleView,
    state: _Working,
    *,
    settings: AssignmentSettingsView,
    members: Callable[[UUID], Sequence[Candidate]],
    counts: Callable[[Sequence[UUID]], Mapping[UUID, int]],
    turns: TurnBook,
    unusable: Callable[[UUID], Sequence[str]],
    departed: Callable[[Sequence[UUID]], Sequence[UUID]],
) -> _Result:
    if rule.strategy == TEAM_ONLY:
        if state.team_locked and rule.team_id != state.team_id:
            # A person chose the team: a rule for another team clears nobody.
            return _Result(OUTCOME_UNCHANGED, "team_chosen_by_person")
        clear = tuple(state.clearable()) if rule.clear_earlier else ()
        team = (
            rule.team_id
            if rule.team_id != state.team_id and not state.team_locked
            else None
        )
        if rule.team_id is None and not clear:
            return _Result(OUTCOME_UNCHANGED, "nothing_to_change")
        return _Result(
            OUTCOME_TEAM_ONLY,
            "team_only",
            team_id=team,
            clear_roles=clear,
            decisive=rule.team_id is not None,
        )

    role = rule.pick_role
    team_for_pool = rule.team_id or state.team_id
    limit = rule.max_open if rule.max_open is not None else settings.max_open
    fill_team = (
        rule.team_id
        if rule.team_id is not None and state.team_id is None and not state.team_locked
        else None
    )

    if rule.strategy == DIRECT or rule.everyone_on_team:
        wanted: list[PersonRole] = []
        notes: list[str] = []
        gone = (
            set(departed([p.person_id for p in rule.people])) if rule.people else set()
        )
        for person in sorted(rule.people, key=lambda p: (p.position, str(p.person_id))):
            if person.person_id in gone:
                notes.append(f"skipped_person:{person.person_id}:left")
                continue
            if person.role in state.chosen:
                notes.append(f"kept_chosen:{person.role}")  # said in the decision
                continue
            if person.role in state.single_roles:
                if state.holders(person.role) or any(
                    w.role == person.role for w in wanted
                ):
                    continue
            elif person.person_id in state.holders(person.role):
                continue
            item = PersonRole(person.role, person.person_id)
            if item not in wanted:
                wanted.append(item)
        traces: tuple[CandidateTrace, ...] = ()
        if (
            rule.everyone_on_team
            and team_for_pool is not None
            and role not in state.chosen
        ):
            pool = members(team_for_pool)
            ids = [c.person_id for c in pool if c.available and c.weight > 0]
            needs = limit is not None
            kept, traces = _eligibility(
                pool, limit=limit, counts=counts(ids) if needs else None
            )
            if role in state.single_roles and (
                state.holders(role) or any(w.role == role for w in wanted)
            ):
                kept = []
            for c in sorted(kept, key=lambda c: str(c.person_id)):
                item = PersonRole(role, c.person_id)
                if c.person_id not in state.holders(role) and item not in wanted:
                    wanted.append(item)
            traces = _mark(traces, {p.person_id for p in wanted})
        if rule.strategy == DIRECT or wanted:
            if wanted:
                return _Result(
                    OUTCOME_ASSIGNED,
                    "assigned",
                    team_id=fill_team,
                    people=tuple(wanted),
                    decisive=True,
                    candidates=traces,
                    notes=tuple(notes),
                )
            if fill_team is not None:
                return _Result(
                    OUTCOME_TEAM_ONLY,
                    "team_filled",
                    team_id=fill_team,
                    notes=tuple(notes),
                )
            return _Result(
                OUTCOME_UNCHANGED,
                "people_left"
                if any(n.startswith("skipped_person") for n in notes)
                else "already_assigned",
                notes=tuple(notes),
            )

    # Round robin and least loaded: one person from the team.
    if role is None:
        return _Result(OUTCOME_NO_CANDIDATES, "no_pick_role")
    if role in state.chosen or state.holders(role):
        return _Result(OUTCOME_UNCHANGED, "role_held")
    if team_for_pool is None:
        return _Result(OUTCOME_NO_CANDIDATES, "no_team")
    pool = members(team_for_pool)
    ids = [c.person_id for c in pool if c.available and c.weight > 0]
    needs_counts = limit is not None or rule.strategy == LEAST_LOADED
    counted = (counts(ids) if ids else {}) if needs_counts else None
    kept, traces = _eligibility(pool, limit=limit, counts=counted)
    if not kept:
        if fill_team is not None:
            return _Result(
                OUTCOME_TEAM_ONLY,
                "nobody_available",
                team_id=fill_team,
                candidates=traces,
            )
        return _Result(OUTCOME_NO_CANDIDATES, "nobody_available", candidates=traces)
    if rule.strategy == LEAST_LOADED:
        by_id = {t.person_id: t for t in traces}
        chosen = min(
            kept,
            key=lambda c: (by_id[c.person_id].open_count or 0, str(c.person_id)),
        )
    elif rule.strategy == ROUND_ROBIN:
        chosen, new_turn = next_turn(kept, turns.read(rule.id))
        turns.record(rule.id, new_turn)
    else:  # pragma: no cover - the table's check constraint refuses others
        return _Result(OUTCOME_NO_CANDIDATES, "unknown_strategy")
    return _Result(
        OUTCOME_ASSIGNED,
        "assigned",
        people=(PersonRole(role, chosen.person_id),),
        decisive=True,
        candidates=_mark(traces, {chosen.person_id}),
    )


def _evaluate(rule: RuleView, state: _Working, **kw) -> _Result:  # type: ignore[no-untyped-def]
    """Evaluate one rule; members the team has but a rule cannot choose are
    named in the trace with a reason, never dropped silently."""
    result = _evaluate_inner(rule, state, **kw)
    team = rule.team_id or state.team_id
    # a rule that names people and no team passes people over too
    if rule.strategy == TEAM_ONLY or (team is None and not rule.people):
        return result
    notes = tuple(kw["unusable"](team))
    if not notes:
        return result
    from dataclasses import replace

    return replace(result, notes=result.notes + notes)


def decide(
    *,
    rules: Sequence[RuleView],
    settings: AssignmentSettingsView,
    request: RuleRequest,
    kind: SubjectKind,
    members: Callable[[UUID], Sequence[Candidate]],
    counts: Callable[[Sequence[UUID]], Mapping[UUID, int]],
    turns: TurnBook,
    unusable: Callable[[UUID], Sequence[str]] = lambda team: (),
    departed: Callable[[Sequence[UUID]], Sequence[UUID]] = lambda ids: (),
) -> tuple[RulesOutcome, tuple[CandidateTrace, ...]]:
    """Decide for one request. Returns the outcome and the winning rule's
    candidates (for the decision record)."""
    if not settings.enabled:
        return RulesOutcome(OUTCOME_DISABLED, None, (), (), None, ()), ()
    ordered = [r for r in order_rules(rules) if r.active]
    initial = _Working(
        request.current_team_id,
        list(request.current_people),
        request.chosen_by_person,
        kind.single_roles,
        kind.uncleared_roles,
    )
    trace: list[RuleTrace] = []
    run = {
        "settings": settings,
        "members": members,
        "counts": counts,
        "turns": turns,
        "unusable": unusable,
        "departed": departed,
    }

    def entry(
        rule: RuleView,
        matched: bool,
        why: str,
        result: _Result | None,
        judged: tuple[dict[str, object], ...] = (),
    ) -> None:
        trace.append(
            RuleTrace(
                rule.id,
                rule.name,
                matched,
                why,
                None if result is None else result.outcome,
                () if result is None else result.candidates,
                () if result is None else result.notes,
                judged,
            )
        )

    if settings.apply == APPLY_ALL:
        state = _Working(
            initial.team_id,
            list(initial.held),
            initial.chosen,
            initial.single_roles,
            initial.uncleared,
        )
        first_effective: UUID | None = None
        any_match = False
        last: _Result | None = None
        for rule in ordered:
            ok, why, judged = match(rule, request, kind)
            if not ok:
                entry(rule, False, why, None, judged)
                continue
            any_match = True
            result = _evaluate(rule, state, **run)  # type: ignore[arg-type]
            entry(rule, True, result.why, result, judged)
            last = result
            if result.effective and first_effective is None:
                first_effective = rule.id
            state.absorb(result)
        if not any_match:
            return RulesOutcome(OUTCOME_NO_RULE, None, (), (), None, tuple(trace)), ()
        people = tuple(state.added)
        if people:
            outcome = OUTCOME_ASSIGNED
        elif state.team_set is not None or state.cleared:
            outcome = OUTCOME_TEAM_ONLY
        else:
            outcome = last.outcome if last is not None else OUTCOME_UNCHANGED
        winner = next((t for t in trace if t.rule_id == first_effective), None)
        candidates = winner.candidates if winner else ()
        return (
            RulesOutcome(
                outcome,
                state.team_set,
                people,
                tuple(sorted(state.cleared)),
                first_effective,
                tuple(trace),
            ),
            candidates,
        )

    # first: the first rule that gives a person or a team, else the first match.
    # Rules are evaluated in order and evaluation stops at the first rule that
    # decides, so a pooled rule whose result is not used takes no turn (today's
    # engine spent a turn on every matching rule; that is a wanted difference).
    results: list[tuple[RuleView, _Result]] = []
    last_matched: tuple[RuleView, _Result] | None = None
    winner_pair: tuple[RuleView, _Result] | None = None
    for rule in ordered:
        ok, why, judged = match(rule, request, kind)
        if winner_pair is not None:
            trace.append(
                RuleTrace(
                    rule.id,
                    rule.name,
                    ok,
                    why,
                    NOT_REACHED if ok else None,
                    conditions=judged,
                )
            )
            continue
        if not ok:
            entry(rule, False, why, None, judged)
            continue
        result = _evaluate(rule, initial, **run)  # type: ignore[arg-type]
        entry(rule, True, result.why, result, judged)
        last_matched = (rule, result)
        if result.decisive:
            winner_pair = (rule, result)
        elif result.outcome in (OUTCOME_ASSIGNED, OUTCOME_TEAM_ONLY):
            results.append((rule, result))
    final = winner_pair or (results[0] if results else last_matched)
    if final is None:
        return RulesOutcome(OUTCOME_NO_RULE, None, (), (), None, tuple(trace)), ()
    rule, result = final
    return (
        RulesOutcome(
            result.outcome,
            result.team_id,
            result.people,
            result.clear_roles,
            rule.id,
            tuple(trace),
        ),
        result.candidates,
    )


__all__ = [
    "NOT_REACHED",
    "TurnBook",
    "TurnState",
    "decide",
    "match",
    "next_turn",
    "order_rules",
]
