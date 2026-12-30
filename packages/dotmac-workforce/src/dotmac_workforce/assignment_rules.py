"""The rules that choose who gets work: what a person does on their page.

A person makes a rule, changes its order, adds conditions, stops it and uses it
again, switches the rules on for a kind of work, and tries a rule out. The
commands are `assignment`'s own; nothing here decides anything. A rule names a
team and people for work: it gives no right and touches no money, and the rules
of a kind of work are off until somebody switches them on.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.action_preview import confirm_worked
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.dataset_query import computed
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ActionField, ListContext, Worked
from dotmac_kernel.models import Party
from dotmac_kernel.record_kind import action
from dotmac_kernel.records import EntriesSection, Entry
from dotmac_kernel.web_surfaces import LocalizedText as T
from sqlalchemy import select

from dotmac_workforce import assignment, conditions, reads
from dotmac_workforce.candidates import WorkforceCandidates
from dotmac_workforce.contracts import (
    APPLY_MODES,
    DIRECT,
    LEAST_LOADED,
    ROUND_ROBIN,
    TEAM_ONLY,
    RulePerson,
    RuleRequest,
    RuleView,
    SaveAssignmentSettings,
    SaveRule,
    SubjectKind,
    WorkforceError,
)
from dotmac_workforce.models import (
    AssignmentDecision,
    AssignmentOutcome,
    AssignmentRule,
    WorkforceTeam,
)
from dotmac_workforce.ports import (
    AssignmentPorts,
    LoadPort,
    subject_kind,
    subject_kinds,
)

READ: Final = "workforce.assignment_rule.read"
CHANGE: Final = "workforce.assignment_rule.change"

_HOW: Final = (
    (TEAM_ONLY, T("workforce.how.team_only", "Give it to the team only")),
    (DIRECT, T("workforce.how.direct", "Give it to one person")),
    (ROUND_ROBIN, T("workforce.how.round_robin", "The team's people in turn")),
    (LEAST_LOADED, T("workforce.how.least_loaded", "Who has the fewest open")),
)
_OPERATORS: Final = (
    (conditions.EQUALS, T("workforce.operator.equals", "is")),
    (conditions.NOT_EQUALS, T("workforce.operator.not_equals", "is not")),
    (conditions.IN, T("workforce.operator.in", "is one of")),
    (conditions.NOT_IN, T("workforce.operator.not_in", "is none of")),
    (conditions.IS_EMPTY, T("workforce.operator.is_empty", "is empty")),
    (conditions.IS_NOT_EMPTY, T("workforce.operator.is_not_empty", "is filled in")),
)
_WHY: Final = {
    "matched": "fits",
    "assigned": "chose",
    "team_only": "gave it to the team",
    "team_filled": "gave it to the team, nobody to add",
    "nobody_available": "nobody in the team can take it",
    # candidates.departed answers both for a one-person rule
    "people_left": "the person is not available",
    "already_assigned": "nobody left to add",
    "role_held": "somebody holds it already",
    "no_team": "no team to choose from",
    "team_chosen_by_person": "a person chose the team",
    "nothing_to_change": "nothing to change",
    "no_pick_role": "no part to give",
    "subject_type": "another kind of work",
}

#: How much open work people hold, said by who owns that kind of work.
_LOADS: dict[str, LoadPort] = {}


def bind_loads(subject_type: str, port: LoadPort) -> None:
    """Used by "Try it" only; a real choice is handed its ports by the asker."""
    _LOADS[subject_type] = port


_NO_MOST: Final = "Most open is not used for a rule for one person. Leave it empty."


class _NoLoads:
    def open_counts(
        self, db: Any, scope: Any, subject_type: str, person_ids: Sequence[UUID]
    ) -> Mapping[UUID, int]:
        return {}


def _blocked(why: str) -> ConflictError:
    return ConflictError(why, code="blocked")


def _said(call: Callable[[], Any]) -> Any:
    try:
        return call()
    except (WorkforceError, ValueError) as exc:
        raise _blocked(str(exc)) from exc


def work_word(code: str) -> str:
    """ "work_orders.visit" -> "Visit"."""
    return code.rsplit(".", 1)[-1].replace("_", " ").capitalize()


def _kinds(ctx: ListContext) -> list[tuple[str, str]]:
    return [(kind.code, work_word(kind.code)) for kind in subject_kinds()]


def _teams(ctx: ListContext) -> list[tuple[str, str]]:
    rows = ctx.db.execute(
        select(WorkforceTeam.id, WorkforceTeam.name)
        .where(WorkforceTeam.tenant_id == ctx.tenant_id, WorkforceTeam.active.is_(True))
        .order_by(WorkforceTeam.name)
    )
    return [(str(key), name) for key, name in rows]


def _people(ctx: ListContext) -> list[tuple[str, str]]:
    from dotmac_workforce import records

    return records._people(ctx)


def _facts(ctx: ListContext) -> list[tuple[str, str]]:
    return [
        (f"{kind.code}:{fact.key}", f"{fact.label} ({work_word(kind.code)})")
        for kind in subject_kinds()
        for fact in kind.facts
    ]


def _one_role(kind: SubjectKind) -> str:
    """The part a chosen person takes: the one only one person holds."""
    if not kind.single_roles:
        raise _blocked("This kind of work has no part to give one person.")
    return sorted(kind.single_roles)[0]


def _scope(ctx: ListContext) -> TenantScope:
    return TenantScope(ctx.tenant_id)


def _rule(ctx: ListContext, record_id: Any) -> RuleView:
    row = ctx.db.get(AssignmentRule, UUID(str(record_id)), with_for_update=True)
    if row is None or row.tenant_id != ctx.tenant_id:
        raise _blocked("This rule was not found.")
    found = reads.rule(ctx.db, scope=_scope(ctx), rule_id=row.id)
    assert found is not None
    return found


def _kind_of(rule: RuleView) -> SubjectKind:
    if len(rule.subject_types) != 1:
        raise _blocked("This rule is not for one kind of work.")
    return _said(lambda: subject_kind(rule.subject_types[0]))


def _as_saved(rule: RuleView) -> SaveRule:
    return SaveRule(
        name=rule.name,
        strategy=rule.strategy,
        at=rule.created_at,
        subject_types=rule.subject_types,
        priority=rule.priority,
        conditions=rule.conditions,
        team_id=rule.team_id,
        everyone_on_team=rule.everyone_on_team,
        clear_earlier=rule.clear_earlier,
        max_open=rule.max_open,
        active=rule.active,
        people=rule.people,
        pick_role=rule.pick_role,
        rule_id=rule.id,
    )


def _save(ctx: ListContext, rule: RuleView, command: SaveRule) -> None:
    _said(
        lambda: assignment.save_rule(
            ctx.db,
            scope=_scope(ctx),
            command=replace(command, at=ctx.now),
            expected_version=rule.version,
        )
    )
    _history(ctx, "changed", rule.id, name=command.name)


def _who(
    ctx: ListContext,
    kind: SubjectKind,
    how: str,
    team: str,
    person: str,
) -> tuple[UUID | None, tuple[RulePerson, ...], str]:
    """``(team, people, the part given)`` of a rule, refused where the way of
    choosing lacks what it chooses from."""
    if team and team not in {key for key, _ in _teams(ctx)}:
        raise _blocked("Choose a team.")
    if how == TEAM_ONLY and not kind.takes_team:
        raise _blocked(
            f"A {work_word(kind.code).lower()} has no team, so this would never "
            "do anything. Choose another way."
        )
    if how in (TEAM_ONLY, ROUND_ROBIN, LEAST_LOADED) and not team:
        raise _blocked("Choose the team.")
    role = _one_role(kind)
    if how != DIRECT:
        return (UUID(team) if team else None), (), role
    if person not in {key for key, _ in _people(ctx)}:
        raise _blocked("Choose the person.")
    return (UUID(team) if team else None), (RulePerson(role, UUID(person), 0),), role


#: What the history holds of who arranged the rules, with its words.
HISTORY: Final = {
    "workforce.assignment_rule.made": "Rule made",
    "workforce.assignment_rule.changed": "Rule changed",
    "workforce.assignment_rule.stopped": "Rule stopped",
    "workforce.assignment_rule.used_again": "Rule used again",
    "workforce.assignment_rule.rules_on": "Rules saved as on for this work",
    "workforce.assignment_rule.rules_off": "Rules saved as off for this work",
}


def _history(ctx: ListContext, code: str, rule_id: UUID, **details: object) -> None:
    """One line on the rule: who did it, and when."""
    write_audit_event(
        ctx.db,
        tenant_id=ctx.tenant_id,
        actor_type="user",
        actor_id=ctx.actor_id,
        actor_party_id=UUID(ctx.actor_id),
        action=f"workforce.assignment_rule.{code}",
        entity_type=AssignmentRule.__table__.fullname,  # type: ignore[attr-defined]
        entity_id=str(rule_id),
        occurred_at=ctx.now,
        details=details,
    )


def create_rule(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    kind = _said(lambda: subject_kind(str(values["work"])))
    how = str(values["how"])
    team, people, role = _who(
        ctx, kind, how, str(values.get("team") or ""), str(values.get("person") or "")
    )
    most = values.get("most_open")
    if how == DIRECT and most not in (None, ""):
        raise _blocked(_NO_MOST)
    command = SaveRule(
        name=str(values["name"]),
        strategy=how,
        at=ctx.now,
        subject_types=(kind.code,),
        priority=int(values.get("priority") or 0),
        team_id=team,
        max_open=None if most in (None, "") else int(most),
        people=people,
        pick_role=None if how == TEAM_ONLY else role,
    )
    made = _said(
        lambda: assignment.save_rule(
            ctx.db, scope=_scope(ctx), command=command, key=f"page:{record_id}"
        )
    )
    _history(ctx, "made", made, name=command.name)
    return made


def change_rule(ctx: ListContext, record_id: str, values: Mapping[str, Any]) -> None:
    """A box left empty keeps what the rule has."""
    rule = _rule(ctx, record_id)
    kind = _kind_of(rule)
    how = str(values.get("how") or rule.strategy)
    team = str(values.get("team") or rule.team_id or "")
    held = str(rule.people[0].person_id) if rule.people else ""
    team_id, people, role = _who(
        ctx, kind, how, team, str(values.get("person") or held)
    )
    most = str(values.get("most_open") or "").strip().lower()
    if most and most != "none" and not most.isdigit():
        raise _blocked('Most open is a number, or "none" for no limit.')
    if how == DIRECT and most.isdigit():
        raise _blocked(_NO_MOST)
    order = values.get("new_order")
    _save(
        ctx,
        rule,
        replace(
            _as_saved(rule),
            name=str(values.get("new_name") or rule.name),
            strategy=how,
            priority=rule.priority if order in (None, "") else int(order),
            team_id=team_id,
            people=people,
            pick_role=None if how == TEAM_ONLY else role,
            everyone_on_team=rule.everyone_on_team and how != TEAM_ONLY,
            clear_earlier=rule.clear_earlier and how == TEAM_ONLY,
            # a rule for one person holds no limit, so none stays behind
            max_open=None
            if most == "none" or how == DIRECT
            else (int(most) if most else rule.max_open),
        ),
    )


def add_condition(ctx: ListContext, record_id: str, values: Mapping[str, Any]) -> None:
    rule = _rule(ctx, record_id)
    kind = _kind_of(rule)
    code, _, key = str(values["fact"]).partition(":")
    if code != kind.code:
        raise _blocked(f"Choose something a {work_word(kind.code).lower()} says.")
    operator = str(values["operator"])
    text = str(values.get("value") or "").strip()
    value: object = text
    if operator in (conditions.IS_EMPTY, conditions.IS_NOT_EMPTY):
        value = None
    elif operator in (conditions.IN, conditions.NOT_IN):
        value = [part.strip() for part in text.split(",") if part.strip()]
    said = {"field_key": key, "operator": operator, "value": value}
    _save(ctx, rule, replace(_as_saved(rule), conditions=(*rule.conditions, said)))


def remove_condition(
    ctx: ListContext, record_id: str, values: Mapping[str, Any]
) -> None:
    rule = _rule(ctx, record_id)
    number = int(values.get("number") or 0)
    if not 1 <= number <= len(rule.conditions):
        raise _blocked("There is no condition of that number.")
    kept = tuple(item for at, item in enumerate(rule.conditions, 1) if at != number)
    _save(ctx, rule, replace(_as_saved(rule), conditions=kept))


def _set_active(active: bool) -> Callable[..., None]:
    def run(ctx: ListContext, record_id: str, values: Any) -> None:
        rule = _rule(ctx, record_id)
        if rule.active is active:
            raise _blocked(
                "The rule is in use already." if active else "The rule is stopped."
            )
        _said(
            lambda: assignment.set_rule_active(
                ctx.db,
                scope=_scope(ctx),
                rule_id=rule.id,
                active=active,
                expected_version=rule.version,
            )
        )
        _history(ctx, "used_again" if active else "stopped", rule.id, name=rule.name)

    return run


def switch_rules(ctx: ListContext, record_id: str, values: Mapping[str, Any]) -> None:
    """For the whole kind of work this rule is for."""
    rule = _rule(ctx, record_id)
    kind = _kind_of(rule)
    held = reads.settings(ctx.db, scope=_scope(ctx), subject_type=kind.code)
    most = str(values.get("most_open") or "").strip().lower()
    if most and most != "none" and not most.isdigit():
        raise _blocked('Most open is a number, or "none" for no limit.')
    command = SaveAssignmentSettings(
        subject_type=kind.code,
        at=ctx.now,
        enabled=str(values["on"]) == "on",
        apply=str(values.get("apply") or held.apply),
        max_open=None if most == "none" else (int(most) if most else held.max_open),
        rerun_facts=held.rerun_facts,
    )
    _said(
        lambda: assignment.save_assignment_settings(
            ctx.db,
            scope=_scope(ctx),
            command=command,
            expected_version=held.version,
        )
    )
    _history(
        ctx,
        "rules_on" if command.enabled else "rules_off",
        rule.id,
        work=work_word(kind.code),
    )


def _names(db: Any, tenant_id: UUID, ids: Sequence[UUID]) -> dict[UUID, str]:
    if not ids:
        return {}
    return dict(
        db.execute(
            select(Party.id, Party.display_name).where(
                Party.tenant_id == tenant_id, Party.id.in_(set(ids))
            )
        ).all()
    )


def try_rules(ctx: ListContext, record_id: str, values: Mapping[str, Any]) -> Worked:
    """What the rules of this kind of work would do with work that says this.
    Reads only: nothing is saved and no turn is taken."""
    rule = _rule_read(ctx, record_id)
    kind = _kind_of(rule)
    facts: dict[str, Any] = {}
    many = {fact.key for fact in kind.facts if fact.many}
    for number in ("1", "2", "3"):
        chosen = str(values.get(f"fact{number}") or "")
        if not chosen:
            continue
        code, _, key = chosen.partition(":")
        if code != kind.code:
            raise _blocked(f"Choose something a {work_word(kind.code).lower()} says.")
        text = str(values.get(f"value{number}") or "").strip()
        facts[key] = (
            tuple(part.strip() for part in text.split(",") if part.strip())
            if key in many
            else text
        )
    loads = _LOADS.get(kind.code)
    traces = _said(
        lambda: assignment.preview_rules(
            ctx.db,
            scope=_scope(ctx),
            request=RuleRequest(
                subject_type=kind.code,
                subject_reference="try",
                facts=facts,
                current_team_id=None,
                current_people=(),
                chosen_by_person=frozenset(),
                at=ctx.now,
            ),
            ports=AssignmentPorts(WorkforceCandidates(), loads or _NoLoads()),
        )
    )
    saved = {r.id: r for r in reads.rules(ctx.db, scope=_scope(ctx))}
    picked: dict[UUID, list[UUID]] = {}
    for trace in traces:
        found = [c.person_id for c in trace.candidates if c.picked]
        one = saved.get(trace.rule_id)
        if not found and one is not None and trace.why == "assigned":
            found = [p.person_id for p in one.people]
        picked[trace.rule_id] = found
    names = _names(ctx.db, ctx.tenant_id, [p for ids in picked.values() for p in ids])
    rows = tuple(
        (
            trace.rule_name,
            _WHY.get(trace.why, "does not fit")
            if trace.result != "not_reached"
            else "an earlier rule decided",
            ", ".join(names.get(p, "") for p in picked[trace.rule_id]),
        )
        for trace in traces
    )
    if loads is None:
        rows += (("", "Open work was not counted.", ""),)
    if kind.not_tried:
        rows += (("", kind.not_tried, ""),)
    return Worked(columns=("Rule", "What it does", "Who"), rows=rows)


def _rule_read(ctx: ListContext, record_id: Any) -> RuleView:
    found = reads.rule(ctx.db, scope=_scope(ctx), rule_id=UUID(str(record_id)))
    if found is None:
        raise _blocked("This rule was not found.")
    return found


def _nothing(ctx: ListContext, record_id: str, values: Any) -> None:
    """ "Try it" shows its answer before the press and saves nothing."""
    confirm_worked()


def _conditions_section(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> list[Entry]:
    rule = reads.rule(ctx.db, scope=_scope(ctx), rule_id=UUID(record_id))
    if rule is None:
        return []
    words = dict(_facts(ctx))
    kind = rule.subject_types[0] if rule.subject_types else ""
    how = {code: label.default for code, label in _OPERATORS}
    said = []
    for number, item in enumerate(rule.conditions, 1):
        key = str(item["field_key"])
        value = item["value"]
        if isinstance(value, (list, tuple)):
            value = ", ".join(str(v) for v in value)
        said.append(
            f"{number}. {words.get(f'{kind}:{key}', key)} "
            f"{how.get(str(item['operator']), item['operator'])} {value or ''}".strip()
        )
    if not said:
        said = ["No condition: the rule fits all such work."]
    return [
        Entry(str(at), rule.created_at, "", line)
        for at, line in enumerate(said[offset : offset + limit], offset)
    ]


#: A candidate the engine itself passed over, in words. Why somebody is away is
#: private: it is only "not available".
_PASSED: Final = {
    "unavailable": "not available",
    "weight_zero": "takes no share of the work",
    "over_limit": "has too much open",
}


def passed_over(trace: Sequence[Mapping[str, Any]]) -> dict[UUID, str]:
    """``{person: why}`` of everybody a choice passed over. What the owner of
    the work said about them wins over the engine's own word."""
    said: dict[UUID, str] = {}
    owned: dict[UUID, str] = {}
    for step in trace:
        for c in step.get("candidates") or ():
            if c.get("excluded"):
                said[UUID(c["person_id"])] = _PASSED.get(c["excluded"], c["excluded"])
        for note in step.get("notes") or ():
            kind, _, rest = str(note).partition(":")
            reference, _, why = rest.partition(":")
            try:
                person = UUID(reference)
            except ValueError:
                continue
            if kind == "unusable_member":
                owned[person] = why
            elif kind == "skipped_person":
                said.setdefault(person, "not available")
    return said | owned


def decision_lines(ctx: ListContext, rows: Sequence[Any]) -> list[Entry]:
    """One line per recorded choice: the work, the rule, who was chosen, who was
    passed over and why, and what became of it."""
    after: dict[UUID, list[Any]] = {}
    for line in ctx.db.scalars(
        select(AssignmentOutcome).where(
            AssignmentOutcome.tenant_id == ctx.tenant_id,
            AssignmentOutcome.decision_id.in_([row.id for row in rows]),
        )
    ):
        after.setdefault(line.decision_id, []).append(line)
    over = {row.id: passed_over(row.trace or ()) for row in rows}
    wanted: list[UUID] = []
    for row in rows:
        wanted += [UUID(p["person_id"]) for p in row.people or ()]
        wanted += list(over[row.id])
        wanted += [o.person_id for o in after.get(row.id, ()) if o.person_id]
    names = _names(ctx.db, ctx.tenant_id, wanted)
    out = []
    for row in rows:
        chosen = [names.get(UUID(p["person_id"]), "") for p in row.people or ()]
        trace = [t for t in row.trace or () if t.get("matched") and t.get("result")]
        because = "; ".join(
            f"{t['rule_name']}: {_WHY.get(t['why'], t['why'])}"
            for t in trace
            if t.get("result") != "not_reached"
        )
        passed = "; ".join(
            f"{names.get(person, '')}: {why}" for person, why in over[row.id].items()
        )
        became = "; ".join(
            f"{names.get(o.person_id, 'team')} {o.code.replace('_', ' ')}"
            for o in after.get(row.id, ())
        )
        said = [
            f"{work_word(row.subject_type)} {row.subject_reference[:8]}",
            f"chose {', '.join(chosen)}" if chosen else "chose no person",
            because or "no rule fitted",
        ]
        if passed:
            said.append(f"passed over: {passed}")
        if became:
            said.append(f"then: {became}")
        out.append(Entry(str(row.id), row.at, "", ". ".join(said)))
    return out


def decisions(ctx: ListContext, *where: Any, limit: int, offset: int) -> list[Entry]:
    rows = ctx.db.scalars(
        select(AssignmentDecision)
        .where(AssignmentDecision.tenant_id == ctx.tenant_id, *where)
        .order_by(AssignmentDecision.at.desc(), AssignmentDecision.id.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    return decision_lines(ctx, rows)


def _chosen_section(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> list[Entry]:
    return decisions(
        ctx,
        AssignmentDecision.rule_id == UUID(record_id),
        limit=limit,
        offset=offset,
    )


def _column(said: Callable[[Any, UUID, list[RuleView]], Mapping[UUID, str]]) -> Any:
    def read(db: Any, scope: Any, ids: Sequence[Any], viewer: Any) -> dict[Any, str]:
        wanted = set(ids)
        found = [
            r
            for r in reads.rules(db, scope=TenantScope(scope.tenant_id))
            if r.id in wanted
        ]
        return dict(said(db, scope.tenant_id, found))

    return read


def _work_column(db: Any, tenant_id: UUID, rules: list[RuleView]) -> dict[UUID, str]:
    return {r.id: ", ".join(map(work_word, r.subject_types)) or "All" for r in rules}


def _gives_column(db: Any, tenant_id: UUID, rules: list[RuleView]) -> dict[UUID, str]:
    teams = dict(
        db.execute(
            select(WorkforceTeam.id, WorkforceTeam.name).where(
                WorkforceTeam.tenant_id == tenant_id
            )
        ).all()
    )
    names = _names(db, tenant_id, [p.person_id for r in rules for p in r.people])
    return {
        r.id: ", ".join(
            [names.get(p.person_id, "") for p in r.people] or [teams.get(r.team_id, "")]
        )
        for r in rules
    }


def _on_column(db: Any, tenant_id: UUID, rules: list[RuleView]) -> dict[UUID, str]:
    scope = TenantScope(tenant_id)
    said = {}
    for rule in rules:
        if len(rule.subject_types) == 1:
            held = reads.settings(db, scope=scope, subject_type=rule.subject_types[0])
            said[rule.id] = "On" if held.enabled else "Off"
    return said


def _ask(name: str, label: str, kind: str = "text", **more: Any) -> ActionField:
    return ActionField(name, T(f"workforce.field.rule_{name}", label), kind, **more)


def _choices(pairs: Sequence[tuple[str, str]]) -> tuple[tuple[str, Any], ...]:
    return tuple((v, T(f"workforce.choice.{v}", word)) for v, word in pairs)


#: What New asks beside the rule's name and order.
CREATE_ASK: Final = (
    _ask("work", "Kind of work", "select", required=True, options=_kinds),
    _ask("how", "How it chooses", "select", required=True, options=_HOW),
    _ask("team", "Team", "select", options=_teams),
    _ask("person", "Person (for one person)", "select", options=_people),
    # a word of its own: the change questions ask it with "none" for no limit
    ActionField(
        "most_open",
        T("workforce.field.rule_most_a_person", "Most open a person may have"),
        "number",
        min_value=0,
    ),
)


def _button(code: str, label: str, run: Callable[..., None], **more: Any) -> Any:
    return action(code, T(f"workforce.action.rule_{code}", label), CHANGE, run, **more)


def _effect(code: str, words: str) -> Any:
    return T(f"workforce.action.rule_{code}.effect", words)


ACTIONS: Final = (
    _button(
        "change",
        "Change",
        change_rule,
        ask=(
            _ask("new_name", "Name", max_length=160),
            _ask("new_order", "Order (higher is tried first)", "number"),
            _ask("how", "How it chooses", "select", options=_HOW),
            _ask("team", "Team", "select", options=_teams),
            _ask("person", "Person (for one person)", "select", options=_people),
            _ask("most_open", 'Most open, or "none"'),
        ),
    ),
    _button(
        "add_condition",
        "Add a condition",
        add_condition,
        ask=(
            _ask("fact", "What the work says", "select", required=True, options=_facts),
            _ask("operator", "How", "select", required=True, options=_OPERATORS),
            _ask("value", "Value (several: with commas)"),
        ),
    ),
    _button(
        "remove_condition",
        "Take a condition off",
        remove_condition,
        ask=(_ask("number", "Condition number", "number", required=True),),
    ),
    _button(
        "stop",
        "Stop",
        _set_active(False),
        confirm=_effect("stop", "The rule chooses nobody until it is used again."),
    ),
    _button(
        "use_again",
        "Use again",
        _set_active(True),
        confirm=_effect("use_again", "The rule counts again."),
    ),
    _button(
        "switch",
        "Rules on or off",
        switch_rules,
        ask=(
            _ask(
                "on",
                "Rules for this kind of work",
                "select",
                required=True,
                options=_choices((("on", "On"), ("off", "Off"))),
            ),
            _ask(
                "apply",
                "Which rules act",
                "select",
                options=_choices(
                    tuple(
                        (mode, "First that fits" if mode == "first" else "All that fit")
                        for mode in APPLY_MODES
                    )
                ),
            ),
            _ask("most_open", 'Most open, or "none"'),
        ),
        confirm=_effect(
            "switch",
            "When on, these rules choose people. That happens without being asked "
            "for tickets, when they come in and again whenever staff change them, "
            "and for visit times a customer chooses. Otherwise somebody presses "
            "Choose by rules.",
        ),
    ),
    _button(
        "try",
        "Try it",
        _nothing,
        ask=tuple(
            field
            for n in ("1", "2", "3")
            for field in (
                _ask(f"fact{n}", f"The work says ({n})", "select", options=_facts),
                _ask(f"value{n}", f"Value ({n})"),
            )
        ),
        works_out=try_rules,
    ),
)

SECTIONS: Final = (
    EntriesSection(
        "rule_conditions",
        T("workforce.section.rule_conditions", "Conditions"),
        _conditions_section,
        read=READ,
    ),
    EntriesSection(
        "rule_chosen",
        T("workforce.section.rule_chosen", "What it chose"),
        _chosen_section,
        read=READ,
    ),
)

COLUMNS: Final = (
    computed("rule_work", "Work", _column(_work_column), permission=READ),
    computed("rule_gives", "Gives to", _column(_gives_column), permission=READ),
    computed("rule_on", "Rules for this work", _column(_on_column), permission=READ),
)

__all__ = [
    "ACTIONS",
    "COLUMNS",
    "CREATE_ASK",
    "HISTORY",
    "SECTIONS",
    "bind_loads",
    "create_rule",
    "decisions",
    "passed_over",
    "work_word",
]
