"""Assignment-rule commands (flush only; the caller owns the transaction).

One engine for every declared subject kind. A command never commits, rolls back
or opens a connection. Creating commands take a retry `key` (the kernel's
at-most-once ledger); changing commands take `expected_version` and change the
row in one `UPDATE ... WHERE version = :expected`.

`propose` decides and records the decision; it never writes a ticket or a
project. Two requests at once cannot take the same turn: the round-robin
position is a row locked (`SELECT ... FOR UPDATE`) until the caller's
transaction ends, and rules are visited in one fixed order.

"""

from __future__ import annotations

import math
import re
from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime
from uuid import UUID, uuid4

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.fingerprints import fingerprint_of
from dotmac_kernel.idempotency import execute_once
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from dotmac_workforce import conditions as conditions_module
from dotmac_workforce import engine
from dotmac_workforce._store import (
    dialect_insert,
    json_safe,
    load_rules,
    load_settings,
    tenant_of,
)
from dotmac_workforce.contracts import (
    APPLY_MODES,
    CHOSEN_TEAM,
    DIRECT,
    LEAST_LOADED,
    OUTCOME_CODES,
    OUTCOME_DISABLED,
    ROUND_ROBIN,
    STRATEGIES,
    TEAM_ONLY,
    TEAM_OUTCOME_CODES,
    AssignmentSettingsView,
    ChangeMember,
    Conflict,
    ImportMember,
    ImportRule,
    ImportTurn,
    InvalidRule,
    RecordOutcome,
    RemoveMember,
    RuleRequest,
    RulesOutcome,
    RuleTrace,
    RuleView,
    SaveAssignmentSettings,
    SaveRule,
    SaveTeam,
    StaleVersion,
    UnknownFact,
)
from dotmac_workforce.models import (
    AssignmentDecision,
    AssignmentOutcome,
    AssignmentRule,
    AssignmentRulePerson,
    AssignmentRuleTurn,
    AssignmentSetting,
    TeamMembership,
    WorkforceTeam,
)
from dotmac_workforce.ports import AssignmentPorts, subject_kind, subject_kinds

_SAVE_RULE_SCOPE = "workforce.assignment_rule.save"
_SAVE_TEAM_SCOPE = "workforce.team.save"
_RECORD_OUTCOME_SCOPE = "workforce.assignment_outcome.record"


# -- validation --------------------------------------------------------------


def _clean_conditions(command: SaveRule) -> list[dict[str, object]]:
    kinds = (
        [subject_kind(code) for code in command.subject_types]
        if command.subject_types
        else list(subject_kinds())
    )
    try:
        return conditions_module.clean_conditions(
            command.conditions,
            [{f.key: f for f in k.facts} for k in kinds],
            all_kinds=bool(command.subject_types),
            known_values=command.known_values,
        )
    except conditions_module.ConditionError as exc:
        cls = (
            UnknownFact
            if exc.code == conditions_module.CONDITION_FIELD_UNDECLARED
            else InvalidRule
        )
        raise cls(str(exc), code=exc.code, index=exc.index) from exc


def _validate_rule(command: SaveRule) -> list[dict[str, object]]:
    if not command.name.strip() or len(command.name) > 160:
        raise InvalidRule("a rule needs a name of up to 160 characters")
    if command.strategy not in STRATEGIES:
        raise InvalidRule(f"strategy must be one of {', '.join(STRATEGIES)}")
    if command.max_open is not None and command.max_open < 0:
        raise InvalidRule("max_open must not be negative")
    pick = (command.pick_role or "").strip()
    if pick and len(pick) > 40:
        raise InvalidRule("pick_role is at most 40 characters")
    if (
        command.strategy in (ROUND_ROBIN, LEAST_LOADED) or command.everyone_on_team
    ) and not pick:
        raise InvalidRule(
            "pick_role is required: name the role a person chosen from the team takes"
        )
    if command.clear_earlier and command.strategy != TEAM_ONLY:
        raise InvalidRule(
            "clear_earlier only applies to a team_only rule; "
            "this strategy would ignore it"
        )
    if command.everyone_on_team and command.strategy == TEAM_ONLY:
        raise InvalidRule("everyone_on_team does not apply to a team_only rule")
    seen: set[tuple[str, UUID]] = set()
    for person in command.people:
        if not person.role.strip() or len(person.role) > 40:
            raise InvalidRule("a rule person needs a role of up to 40 characters")
        if (person.role, person.person_id) in seen:
            raise InvalidRule("a person appears twice in the same role")
        seen.add((person.role, person.person_id))
    if command.strategy == TEAM_ONLY and command.people:
        raise InvalidRule("a team-only rule names no people")
    if (
        command.strategy == DIRECT
        and not command.people
        and not command.everyone_on_team
    ):
        raise InvalidRule("a direct rule needs people or everyone_on_team")
    kinds = (
        [subject_kind(code) for code in command.subject_types]
        if command.subject_types
        else list(subject_kinds())
    )
    for kind in kinds:
        for role in kind.single_roles:
            if len({p.person_id for p in command.people if p.role == role}) > 1:
                raise InvalidRule(
                    f"role {role!r} holds one person at a time "
                    "but the rule names several"
                )
    return _clean_conditions(command)


def _guard_version(
    updated: int, db: Session, model: type, tenant_id: UUID, row_id: UUID
) -> None:
    if updated:
        return
    exists = db.scalar(
        select(model.id).where(model.tenant_id == tenant_id, model.id == row_id)  # type: ignore[attr-defined]
    )
    if exists is None:
        raise Conflict("the row was not found")
    raise StaleVersion("the row changed since it was read")


# -- rules -------------------------------------------------------------------


def _write_people(
    db: Session, tenant_id: UUID, rule_id: UUID, command: SaveRule, at: datetime
) -> None:
    db.execute(
        delete(AssignmentRulePerson).where(
            AssignmentRulePerson.tenant_id == tenant_id,
            AssignmentRulePerson.rule_id == rule_id,
        )
    )
    ordered = sorted(
        enumerate(command.people), key=lambda item: (item[1].position, item[0])
    )
    for index, (_, person) in enumerate(ordered):
        db.add(
            AssignmentRulePerson(
                tenant_id=tenant_id,
                rule_id=rule_id,
                role=person.role,
                person_id=person.person_id,
                position=index,
                created_at=at,
                updated_at=at,
            )
        )


def _rule_values(
    command: SaveRule, conditions: list[dict[str, object]]
) -> dict[str, object]:
    return {
        "name": command.name.strip(),
        "subject_types": list(command.subject_types),
        "priority": command.priority,
        "conditions": conditions,
        "team_id": command.team_id,
        "strategy": command.strategy,
        "everyone_on_team": command.everyone_on_team,
        "clear_earlier": command.clear_earlier,
        "max_open": command.max_open,
        "active": command.active,
        "pick_role": (command.pick_role or "").strip() or None,
    }


def save_rule(
    db: Session,
    *,
    scope: TenantScope,
    command: SaveRule,
    expected_version: int | None = None,
    key: str | None = None,
) -> UUID:
    """Create a rule once per `key`, or replace one at `expected_version`."""
    tenant_id = tenant_of(scope)
    conditions = _validate_rule(command)
    values = _rule_values(command, conditions)
    if command.rule_id is not None:
        if expected_version is None:
            raise InvalidRule("changing a rule needs expected_version")
        updated = db.execute(
            update(AssignmentRule)
            .where(
                AssignmentRule.tenant_id == tenant_id,
                AssignmentRule.id == command.rule_id,
                AssignmentRule.version == expected_version,
            )
            .values(**values, version=expected_version + 1, updated_at=command.at)
        ).rowcount
        _guard_version(updated, db, AssignmentRule, tenant_id, command.rule_id)
        _write_people(db, tenant_id, command.rule_id, command, command.at)
        db.flush()
        return command.rule_id
    if not key:
        raise InvalidRule("creating a rule needs a retry key")
    fingerprint = fingerprint_of(
        {
            "values": json_safe(values),
            "people": json_safe(
                [(p.role, p.person_id, p.position) for p in command.people]
            ),
        }
    )

    def operation(session: Session) -> dict[str, object]:
        rule_id = uuid4()
        session.add(
            AssignmentRule(
                id=rule_id,
                tenant_id=tenant_id,
                version=1,
                created_at=command.at,
                updated_at=command.at,
                **values,
            )
        )
        session.flush()
        _write_people(session, tenant_id, rule_id, command, command.at)
        session.flush()
        return {"rule_id": str(rule_id)}

    outcome = execute_once(
        db,
        tenant_id=tenant_id,
        scope=_SAVE_RULE_SCOPE,
        key=key,
        operation=operation,
        fingerprint=fingerprint,
    )
    return UUID(str(outcome.result["rule_id"]))


def set_rule_active(
    db: Session,
    *,
    scope: TenantScope,
    rule_id: UUID,
    active: bool,
    expected_version: int,
) -> None:
    tenant_id = tenant_of(scope)
    updated = db.execute(
        update(AssignmentRule)
        .where(
            AssignmentRule.tenant_id == tenant_id,
            AssignmentRule.id == rule_id,
            AssignmentRule.version == expected_version,
        )
        .values(active=active, version=expected_version + 1)
    ).rowcount
    _guard_version(updated, db, AssignmentRule, tenant_id, rule_id)
    db.flush()


def save_assignment_settings(
    db: Session,
    *,
    scope: TenantScope,
    command: SaveAssignmentSettings,
    expected_version: int,
) -> None:
    """Save one subject kind's settings. `expected_version` 0 creates them."""
    tenant_id = tenant_of(scope)
    kind = subject_kind(command.subject_type)
    if command.apply not in APPLY_MODES:
        raise InvalidRule("apply must be 'first' or 'all'")
    if command.max_open is not None and command.max_open < 0:
        raise InvalidRule("max_open must not be negative")
    for fact in command.rerun_facts:
        if fact not in {f.key for f in kind.facts}:
            raise UnknownFact(
                f"fact {fact!r} is not declared for {kind.code!r}",
                code=conditions_module.CONDITION_FIELD_UNDECLARED,
            )
    values = {
        "enabled": command.enabled,
        "apply": command.apply,
        "max_open": command.max_open,
        "rerun_facts": list(command.rerun_facts),
    }
    if expected_version == 0:
        inserted = db.execute(
            dialect_insert(db, AssignmentSetting)
            .values(
                id=uuid4(),
                tenant_id=tenant_id,
                subject_type=command.subject_type,
                version=1,
                created_at=command.at,
                updated_at=command.at,
                **values,
            )
            .on_conflict_do_nothing()
            .returning(AssignmentSetting.id)
        ).first()
        if inserted is None:
            raise StaleVersion("the settings were saved by someone else")
    else:
        updated = db.execute(
            update(AssignmentSetting)
            .where(
                AssignmentSetting.tenant_id == tenant_id,
                AssignmentSetting.subject_type == command.subject_type,
                AssignmentSetting.version == expected_version,
            )
            .values(**values, version=expected_version + 1, updated_at=command.at)
        ).rowcount
        if not updated:
            raise StaleVersion("the settings changed since they were read")
    db.flush()


# -- deciding ----------------------------------------------------------------


class _LockedTurns:
    """Round-robin positions, each row locked until the transaction ends."""

    def __init__(self, db: Session, tenant_id: UUID, at: datetime) -> None:
        self._db, self._tenant, self._at = db, tenant_id, at
        self._seen: dict[UUID, engine.TurnState] = {}

    order: list[UUID]

    def prelock(self, rule_ids: Sequence[UUID]) -> None:
        """Lock the turn rows of the rules that may act, always in rule-id
        order, so two requests can never wait on each other in a circle."""
        self.order = []
        for rule_id in sorted(rule_ids, key=str):
            self.read(rule_id)
            self.order.append(rule_id)

    def read(self, rule_id: UUID) -> engine.TurnState:
        if rule_id in self._seen:
            return self._seen[rule_id]
        self._db.execute(
            dialect_insert(self._db, AssignmentRuleTurn)
            .values(
                id=uuid4(),
                tenant_id=self._tenant,
                rule_id=rule_id,
                last_person_id=None,
                given=0,
                created_at=self._at,
                updated_at=self._at,
            )
            .on_conflict_do_nothing()
        )
        row = self._db.execute(
            select(AssignmentRuleTurn.last_person_id, AssignmentRuleTurn.given)
            .where(
                AssignmentRuleTurn.tenant_id == self._tenant,
                AssignmentRuleTurn.rule_id == rule_id,
            )
            .with_for_update()
        ).one()
        state = engine.TurnState(row[0], row[1])
        self._seen[rule_id] = state
        return state

    def record(self, rule_id: UUID, state: engine.TurnState) -> None:
        self._db.execute(
            update(AssignmentRuleTurn)
            .where(
                AssignmentRuleTurn.tenant_id == self._tenant,
                AssignmentRuleTurn.rule_id == rule_id,
            )
            .values(
                last_person_id=state.last_person_id,
                given=state.given,
                updated_at=self._at,
            )
        )
        self._seen[rule_id] = state


class _SimulatedTurns:
    """Reads positions without locking or writing; changes stay in memory."""

    def __init__(self, db: Session, tenant_id: UUID) -> None:
        self._db, self._tenant = db, tenant_id
        self._seen: dict[UUID, engine.TurnState] = {}

    def read(self, rule_id: UUID) -> engine.TurnState:
        if rule_id not in self._seen:
            row = self._db.execute(
                select(
                    AssignmentRuleTurn.last_person_id, AssignmentRuleTurn.given
                ).where(
                    AssignmentRuleTurn.tenant_id == self._tenant,
                    AssignmentRuleTurn.rule_id == rule_id,
                )
            ).one_or_none()
            self._seen[rule_id] = (
                engine.TurnState() if row is None else engine.TurnState(row[0], row[1])
            )
        return self._seen[rule_id]

    def record(self, rule_id: UUID, state: engine.TurnState) -> None:
        self._seen[rule_id] = state


def _storable(value: object, depth: int = 0) -> object:
    """A fact value that can be saved and judged. Text, lists, numbers, true/false
    and null stay as sent; a set is a sorted list; anything else (a UUID, a date,
    bytes, NaN, a mapping, ...) becomes a marker naming only its type, which
    never matches and judges `invalid`. A bad fact never stops a save."""
    if value is None or isinstance(value, (bool, str)):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else _unreadable(value)
    if isinstance(value, (set, frozenset)):
        items = [_storable(v, depth + 1) for v in value]
        return sorted(items, key=lambda v: (type(v).__name__, str(v)))
    if isinstance(value, (list, tuple)) and depth < 3:
        return [_storable(v, depth + 1) for v in value]
    return _unreadable(value)


def _unreadable(value: object) -> dict[str, str]:
    name = re.sub(r"[^A-Za-z0-9_.]", "_", type(value).__name__)[:60]
    return {"unreadable_type": name}


def _readable(request: RuleRequest) -> RuleRequest:
    return replace(request, facts={k: _storable(v) for k, v in request.facts.items()})


def _check_request(request: RuleRequest) -> None:
    kind = subject_kind(request.subject_type)
    for fact in request.facts:
        if fact not in {f.key for f in kind.facts}:
            raise UnknownFact(
                f"fact {fact!r} is not declared for {kind.code!r}",
                code=conditions_module.CONDITION_FIELD_UNDECLARED,
            )
    known = kind.roles | kind.single_roles | kind.uncleared_roles | {CHOSEN_TEAM}
    unknown = sorted(set(request.chosen_by_person) - known)
    if unknown:
        raise InvalidRule(
            f"chosen_by_person names {unknown}, which {kind.code!r} does not declare "
            f"(roles, or CHOSEN_TEAM for the team)"
        )
    if not request.subject_reference.strip():
        raise InvalidRule("a request needs a subject reference")


def _unusable(
    db: Session, scope: TenantScope, ports: AssignmentPorts, team: UUID
) -> list[str]:
    """Members a candidate port reports it cannot offer (optional `unusable`)."""
    report = getattr(ports.candidates, "unusable", None)
    if report is None:
        return []
    return [f"unusable_member:{ref}:{why}" for ref, why in report(db, scope, team)]


def _departed(
    db: Session, scope: TenantScope, ports: AssignmentPorts, ids: Sequence[UUID]
) -> list[UUID]:
    """People a candidate port says have left (optional `departed`)."""
    report = getattr(ports.candidates, "departed", None)
    return [] if report is None else list(report(db, scope, list(ids)))


def _run(
    db: Session,
    scope: TenantScope,
    request: RuleRequest,
    ports: AssignmentPorts,
    *,
    turns: engine.TurnBook,
    rules: Sequence[RuleView],
    force_enabled: bool = False,
) -> tuple[RulesOutcome, tuple[object, ...], AssignmentSettingsView]:
    tenant_id = tenant_of(scope)
    kind = subject_kind(request.subject_type)
    settings = load_settings(db, tenant_id, request.subject_type)
    if force_enabled and not settings.enabled:
        settings = type(settings)(
            settings.subject_type,
            True,
            settings.apply,
            settings.max_open,
            settings.rerun_facts,
            settings.version,
        )
    outcome, candidates = engine.decide(
        rules=rules,
        settings=settings,
        request=request,
        kind=kind,
        members=lambda team: ports.candidates.members(db, scope, team),
        counts=lambda ids: ports.loads.open_counts(
            db, scope, request.subject_type, list(ids)
        ),
        unusable=lambda team: _unusable(db, scope, ports, team),
        departed=lambda ids: _departed(db, scope, ports, ids),
        turns=turns,
    )
    return outcome, candidates, settings


def propose(
    db: Session, *, scope: TenantScope, request: RuleRequest, ports: AssignmentPorts
) -> RulesOutcome:
    """Decide and record the decision. Writes no ticket or project; takes the
    round-robin turn of the winning rule, locked until the caller commits."""
    _check_request(request)
    request = _readable(request)
    kind = subject_kind(request.subject_type)
    tenant_id = tenant_of(scope)
    rules = load_rules(db, tenant_id, subject_type=request.subject_type, active=True)
    turns = _LockedTurns(db, tenant_id, request.at)
    if load_settings(db, tenant_id, request.subject_type).enabled:
        turns.prelock(
            [
                r.id
                for r in rules
                if r.strategy == ROUND_ROBIN and engine.match(r, request, kind)[0]
            ]
        )
    outcome, candidates, _ = _run(db, scope, request, ports, turns=turns, rules=rules)
    if outcome.outcome == OUTCOME_DISABLED:
        return outcome
    version = next((r.version for r in rules if r.id == outcome.rule_id), None)
    evaluated = {
        t.rule_id for t in outcome.trace if t.matched and t.result != engine.NOT_REACHED
    }
    acted = [r for r in engine.order_rules(rules) if r.id in evaluated]
    decision_id = uuid4()
    db.add(
        AssignmentDecision(
            id=decision_id,
            tenant_id=tenant_id,
            subject_type=request.subject_type,
            subject_reference=request.subject_reference,
            outcome=outcome.outcome,
            rule_id=outcome.rule_id,
            rule_version=version,
            team_id=outcome.team_id,
            people=[
                {"role": p.role, "person_id": str(p.person_id)} for p in outcome.people
            ],
            candidates=[_candidate_json(c) for c in candidates],
            trace=[_trace_json(t) for t in outcome.trace],
            facts=dict(request.facts),
            rules=[_rule_copy(r) for r in acted],
            at=request.at,
            actor_reference=request.actor_reference,
            created_at=request.at,
            updated_at=request.at,
        )
    )
    db.flush()
    return replace(outcome, decision_id=decision_id)


def _rule_copy(r: RuleView) -> dict[str, object]:
    """The rule as it was when it acted (kept with the decision)."""
    return {
        "id": str(r.id),
        "name": r.name,
        "version": r.version,
        "subject_types": list(r.subject_types),
        "priority": r.priority,
        "conditions": [dict(c) for c in r.conditions],
        "strategy": r.strategy,
        "team_id": None if r.team_id is None else str(r.team_id),
        "pick_role": r.pick_role,
        "everyone_on_team": r.everyone_on_team,
        "clear_earlier": r.clear_earlier,
        "max_open": r.max_open,
        "people": [
            {"role": p.role, "person_id": str(p.person_id), "position": p.position}
            for p in r.people
        ],
    }


def _candidate_json(c: object) -> dict[str, object]:
    return {
        "person_id": str(c.person_id),  # type: ignore[attr-defined]
        "available": c.available,  # type: ignore[attr-defined]
        "weight": c.weight,  # type: ignore[attr-defined]
        "open_count": c.open_count,  # type: ignore[attr-defined]
        "excluded": c.excluded,  # type: ignore[attr-defined]
        "picked": c.picked,  # type: ignore[attr-defined]
    }


def _trace_json(t: RuleTrace) -> dict[str, object]:
    return {
        "rule_id": str(t.rule_id),
        "rule_name": t.rule_name,
        "matched": t.matched,
        "why": t.why,
        "result": t.result,
        "candidates": [_candidate_json(c) for c in t.candidates],
        "notes": list(t.notes),
        "conditions": [dict(c) for c in t.conditions],
    }


def preview_rules(
    db: Session,
    *,
    scope: TenantScope,
    request: RuleRequest,
    ports: AssignmentPorts,
    candidate_rules: Sequence[RuleView] | None = None,
) -> tuple[RuleTrace, ...]:
    """What the rules would do, with nothing saved and no turn moved.

    Works even while the subject kind has rules switched off. `candidate_rules`
    tests rules that are not saved (built by the caller) in place of the stored
    active ones."""
    _check_request(request)
    request = _readable(request)
    tenant_id = tenant_of(scope)
    rules = (
        list(candidate_rules)
        if candidate_rules is not None
        else load_rules(db, tenant_id, subject_type=request.subject_type, active=True)
    )
    outcome, _, _ = _run(
        db,
        scope,
        request,
        ports,
        turns=_SimulatedTurns(db, tenant_id),
        rules=rules,
        force_enabled=True,
    )
    return outcome.trace


# -- teams and members -------------------------------------------------------


def save_team(
    db: Session,
    *,
    scope: TenantScope,
    command: SaveTeam,
    expected_version: int | None = None,
    key: str | None = None,
) -> UUID:
    tenant_id = tenant_of(scope)
    code, name = command.code.strip(), command.name.strip()
    if not code or not name:
        raise InvalidRule("a team needs a code and a name")
    values = {
        "code": code,
        "name": name,
        "description": command.description,
        "lead_reference": command.lead_reference,
        "auto_assign": command.auto_assign,
        "active": command.active,
    }
    if command.team_id is not None:
        if expected_version is None:
            raise InvalidRule("changing a team needs expected_version")
        updated = db.execute(
            update(WorkforceTeam)
            .where(
                WorkforceTeam.tenant_id == tenant_id,
                WorkforceTeam.id == command.team_id,
                WorkforceTeam.version == expected_version,
            )
            .values(**values, version=expected_version + 1)
        ).rowcount
        _guard_version(updated, db, WorkforceTeam, tenant_id, command.team_id)
        db.flush()
        return command.team_id
    if not key:
        raise InvalidRule("creating a team needs a retry key")

    def operation(session: Session) -> dict[str, object]:
        team_id = uuid4()
        session.add(WorkforceTeam(id=team_id, tenant_id=tenant_id, version=1, **values))
        session.flush()
        return {"team_id": str(team_id)}

    outcome = execute_once(
        db,
        tenant_id=tenant_id,
        scope=_SAVE_TEAM_SCOPE,
        key=key,
        operation=operation,
        fingerprint=fingerprint_of(values),
    )
    return UUID(str(outcome.result["team_id"]))


def record_outcome(
    db: Session, *, scope: TenantScope, command: RecordOutcome, key: str
) -> UUID:
    """Add one line saying what really happened to one person after a decision
    was applied (assigned, skipped, kept because a person chose it ...). The
    decision is never changed. Once per attempt: the same key gives the same
    line; a new attempt takes a new key."""
    tenant_id = tenant_of(scope)
    if not key:
        raise InvalidRule("recording an outcome needs a retry key")
    if command.code not in OUTCOME_CODES:
        raise InvalidRule(f"an outcome code is one of {', '.join(OUTCOME_CODES)}")
    if (command.person_id is None) == (command.team_id is None):
        raise InvalidRule("an outcome names a person or a team, not both or neither")
    if command.person_id is not None:
        if (
            not isinstance(command.person_id, UUID)
            or command.code in TEAM_OUTCOME_CODES
        ):
            raise InvalidRule("an outcome about a person names a person code and id")
    elif (
        not isinstance(command.team_id, UUID) or command.code not in TEAM_OUTCOME_CODES
    ):
        raise InvalidRule("an outcome about a team names a team code and id")
    if command.at.tzinfo is None:
        raise InvalidRule("an outcome time must carry a time zone")
    known = db.scalar(
        select(AssignmentDecision.id).where(
            AssignmentDecision.tenant_id == tenant_id,
            AssignmentDecision.id == command.decision_id,
        )
    )
    if known is None:
        raise InvalidRule("the decision is not known")
    values = {
        "decision_id": str(command.decision_id),
        "person_id": None if command.person_id is None else str(command.person_id),
        "team_id": None if command.team_id is None else str(command.team_id),
        "code": command.code,
        "at": command.at.isoformat(),
    }

    def operation(session: Session) -> dict[str, object]:
        line = uuid4()
        session.add(
            AssignmentOutcome(
                id=line,
                tenant_id=tenant_id,
                decision_id=command.decision_id,
                person_id=command.person_id,
                team_id=command.team_id,
                code=command.code,
                at=command.at,
            )
        )
        session.flush()
        return {"outcome_id": str(line)}

    outcome = execute_once(
        db,
        tenant_id=tenant_id,
        scope=_RECORD_OUTCOME_SCOPE,
        key=key,
        operation=operation,
        fingerprint=fingerprint_of(values),
    )
    return UUID(str(outcome.result["outcome_id"]))


def _check_member(weight: int, role: str | None, worker: str) -> str:
    if not 0 <= weight <= 100:
        raise InvalidRule("weight must be between 0 and 100")
    if role is not None and len(role) > 40:
        raise InvalidRule("role is at most 40 characters")
    worker = worker.strip()
    if not worker:
        raise InvalidRule("worker reference must not be empty")
    return worker


def _team_exists(db: Session, tenant_id: UUID, team_id: UUID) -> None:
    if (
        db.scalar(
            select(WorkforceTeam.id).where(
                WorkforceTeam.tenant_id == tenant_id,
                WorkforceTeam.id == team_id,
                WorkforceTeam.active.is_(True),
            )
        )
        is None
    ):
        raise Conflict("workforce team was not found or is inactive")


def _upsert_member(
    db: Session,
    tenant_id: UUID,
    *,
    team_id: UUID,
    worker: str,
    joined_at: datetime,
    role: str | None,
    available: bool,
    weight: int,
    left_at: datetime | None,
) -> None:
    insert = dialect_insert(db, TeamMembership).values(
        id=uuid4(),
        tenant_id=tenant_id,
        team_id=team_id,
        worker_reference=worker,
        active=left_at is None,
        joined_at=joined_at,
        role=role,
        available=available,
        weight=weight,
        left_at=left_at,
        created_at=joined_at,
        updated_at=joined_at,
    )
    db.execute(
        insert.on_conflict_do_update(
            index_elements=["tenant_id", "team_id", "worker_reference"],
            set_={
                "active": left_at is None,
                "role": role,
                "available": available,
                "weight": weight,
                "left_at": left_at,
                "updated_at": joined_at,
            },
        )
    )
    db.flush()


def change_member(db: Session, *, scope: TenantScope, command: ChangeMember) -> None:
    """Add a person to a team, or change their role, availability or weight."""
    tenant_id = tenant_of(scope)
    worker = _check_member(command.weight, command.role, command.worker_reference)
    _team_exists(db, tenant_id, command.team_id)
    _upsert_member(
        db,
        tenant_id,
        team_id=command.team_id,
        worker=worker,
        joined_at=command.at,
        role=command.role,
        available=command.available,
        weight=command.weight,
        left_at=None,
    )


def remove_member(db: Session, *, scope: TenantScope, command: RemoveMember) -> None:
    tenant_id = tenant_of(scope)
    updated = db.execute(
        update(TeamMembership)
        .where(
            TeamMembership.tenant_id == tenant_id,
            TeamMembership.team_id == command.team_id,
            TeamMembership.worker_reference == command.worker_reference,
            TeamMembership.left_at.is_(None),
        )
        .values(left_at=command.at, active=False, updated_at=command.at)
    ).rowcount
    if not updated:
        raise Conflict("the person is not an active member of the team")
    db.flush()


# -- imports (ids, dates and positions kept; nothing is judged) ----------------


def import_rule(db: Session, *, scope: TenantScope, command: ImportRule) -> UUID:
    tenant_id = tenant_of(scope)
    rule = command.rule
    conditions = _validate_rule(rule)
    values = _rule_values(rule, conditions)
    if (
        db.scalar(
            select(AssignmentRule.id).where(
                AssignmentRule.tenant_id == tenant_id,
                AssignmentRule.id == command.rule_id,
            )
        )
        is not None
    ):
        return command.rule_id  # already imported: running it again changes nothing
    db.add(
        AssignmentRule(
            id=command.rule_id,
            tenant_id=tenant_id,
            version=command.version,
            created_at=command.created_at,
            updated_at=command.created_at,
            **values,
        )
    )
    db.flush()
    _write_people(db, tenant_id, command.rule_id, rule, command.created_at)
    db.flush()
    return command.rule_id


def import_turn(db: Session, *, scope: TenantScope, command: ImportTurn) -> None:
    tenant_id = tenant_of(scope)
    if command.given < 0:
        raise InvalidRule("given must not be negative")
    insert = dialect_insert(db, AssignmentRuleTurn).values(
        id=uuid4(),
        tenant_id=tenant_id,
        rule_id=command.rule_id,
        last_person_id=command.last_person_id,
        given=command.given,
    )
    db.execute(
        insert.on_conflict_do_update(
            index_elements=["tenant_id", "rule_id"],
            set_={"last_person_id": command.last_person_id, "given": command.given},
        )
    )
    db.flush()


def import_member(db: Session, *, scope: TenantScope, command: ImportMember) -> None:
    tenant_id = tenant_of(scope)
    worker = _check_member(command.weight, command.role, command.worker_reference)
    # A past member of a team that has since closed is still history: only the
    # team itself must exist.
    if (
        db.scalar(
            select(WorkforceTeam.id).where(
                WorkforceTeam.tenant_id == tenant_id,
                WorkforceTeam.id == command.team_id,
            )
        )
        is None
    ):
        raise Conflict("workforce team was not found")
    _upsert_member(
        db,
        tenant_id,
        team_id=command.team_id,
        worker=worker,
        joined_at=command.joined_at,
        role=command.role,
        available=command.available,
        weight=command.weight,
        left_at=command.left_at,
    )


__all__ = [
    "change_member",
    "import_member",
    "import_rule",
    "import_turn",
    "preview_rules",
    "propose",
    "remove_member",
    "save_assignment_settings",
    "save_rule",
    "save_team",
    "set_rule_active",
]
