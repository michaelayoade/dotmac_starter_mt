"""The proof: the rules choose the same people as today's Sub code.

`cases/sub_saved_cases.json` holds made-up cases (made-up ids, no personal data)
that were run through today's Sub assignment code; `today` and `final` are what
that code produced. The rules and facts in the file are already in the engine's
own form (conditions list, new fact names); turning Sub's old rules into that
form is the move tool's job, and the old-form cases live with it. Here the same
cases run through the shared engine, with two test-side pieces that stand in for
the application: `Ticket`/`Project` appliers (the application applies an outcome
to its own rows) and in-memory ports.
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

import pytest
from assignment_support import (
    PROJECT,
    TICKET,
    at,
    declare_kinds,
    ports,
    uid,
)
from conftest import tenant_session
from dotmac_kernel.cache import TenantScope
from dotmac_workforce import (
    Candidate,
    ImportRule,
    ImportTurn,
    PersonRole,
    RulePerson,
    RuleRequest,
    SaveAssignmentSettings,
    SaveRule,
    assignment,
)

CASES = json.loads((Path(__file__).parent / "cases/sub_saved_cases.json").read_text())
WANTED = {
    (d["kind"], d["case"], d["step"]): d
    for d in json.loads(
        (Path(__file__).parent / "cases/wanted_differences.json").read_text()
    )["differences"]
}
PEOPLE = {k: uuid.UUID(v) for k, v in CASES["people"].items()}
BACK = {v: k for k, v in PEOPLE.items()}
TEAM_IDS = {name: uid(f"team/{name}") for name in CASES["teams"]}


def _person(label: str | None) -> uuid.UUID | None:
    return None if label is None else PEOPLE[label]


def make_rule(rule: dict[str, Any], kind: str) -> SaveRule:
    """A saved engine rule (already in the engine's own form) as a command."""
    return SaveRule(
        name=rule["name"],
        priority=rule["priority"],
        at=at(rule["index"]),
        subject_types=(kind,),
        conditions=rule["conditions"],
        strategy=rule["strategy"],
        team_id=TEAM_IDS[rule["team"]] if rule["team"] else None,
        pick_role=rule["pick_role"],
        clear_earlier=rule["clear_earlier"],
        people=tuple(RulePerson(r, PEOPLE[p]) for r, p in rule["people"]),
    )


def _members() -> dict[uuid.UUID, list[Candidate]]:
    return {
        TEAM_IDS[t]: [Candidate(PEOPLE[m]) for m in ms]
        for t, ms in CASES["teams"].items()
    }


def _setup(db, tenant, case, kind, *, apply, max_open=None):  # type: ignore[no-untyped-def]
    scope = TenantScope(tenant)
    ids: dict[str, uuid.UUID] = {}
    assignment.save_assignment_settings(
        db,
        scope=scope,
        command=SaveAssignmentSettings(kind, at(0), True, apply, max_open),
        expected_version=0,
    )
    for rule in case["rules"]:
        i = rule["index"]
        command = make_rule(rule, kind)
        rule_id = uid(f"{case['name']}/{i}")
        assignment.import_rule(
            db, scope=scope, command=ImportRule(command, rule_id, at(i))
        )
        ids[rule["name"]] = rule_id
        if rule.get("last"):
            assignment.import_turn(
                db,
                scope=scope,
                command=ImportTurn(rule_id, PEOPLE[rule["last"]], 1),
            )
    fallback = case.get("fallback_rule")
    if fallback:
        n = max([r["index"] for r in case["rules"]], default=-1) + 1
        who = [
            ("manager", PEOPLE[fallback["manager"]]),
            ("technician", PEOPLE[fallback["technician"]]),
        ]
        who += [("technician", PEOPLE[a]) for a in fallback["assignees"]]
        command = SaveRule(
            name="fallback",
            strategy="direct",
            priority=-100,
            at=at(n),
            subject_types=(kind,),
            conditions=[{"field_key": "place", "operator": "in", "value": ["XX-EAST"]}],
            team_id=TEAM_IDS[fallback["team"]],
            people=tuple(RulePerson(r, p) for r, p in who),
            everyone_on_team=True,
            pick_role="technician",
        )
        assignment.import_rule(
            db,
            scope=scope,
            command=ImportRule(command, uid(f"{case['name']}/fallback"), at(n)),
        )
    return scope


def _expected(
    kind: str, case: dict[str, Any], number: int, step: dict[str, Any]
) -> dict[str, Any]:
    """Today's saved result, unless a named wanted difference replaces it."""
    wanted = WANTED.get((kind, case["name"], number))
    if wanted is None:
        return step["final"]
    assert wanted["new"] != step["final"], "a wanted difference must differ from today"
    return wanted["new"]


def _comparable(case: dict[str, Any], final: dict[str, Any]) -> dict[str, Any]:
    """Region cases keep the technician in its own field today; the engine has
    one technician role, so compare the union."""
    if not case.get("fallback_rule"):
        return final
    union = set(final["assignees"]) | (
        {final["technician_field"]} if final.get("technician_field") else set()
    )
    return {
        "team": final["team"],
        "manager": final["manager"],
        "assignees": sorted(union),
    }


# -- tickets -----------------------------------------------------------------


def _ticket_state(spec: dict[str, Any]) -> dict[str, Any]:
    assignees = {_person(p) for p in spec.get("assignees") or []}
    assigned = _person(spec.get("assigned_to"))
    if assigned:
        assignees.add(assigned)
    return {
        "team": TEAM_IDS[spec["team"]] if spec.get("team") else None,
        "assigned_to": assigned,
        "assignees": assignees,
        "manager": _person(spec.get("manager")),
        "site_coordinator": None,
    }


def _ticket_people(state: dict[str, Any]) -> tuple[PersonRole, ...]:
    held = [PersonRole("technician", p) for p in sorted(state["assignees"], key=str)]
    if state["manager"]:
        held.append(PersonRole("manager", state["manager"]))
    if state["site_coordinator"]:
        held.append(PersonRole("site_coordinator", state["site_coordinator"]))
    return tuple(held)


def _apply_ticket(state: dict[str, Any], outcome) -> None:  # type: ignore[no-untyped-def]
    for role in outcome.clear_roles:
        if role == "technician":
            state["assigned_to"], state["assignees"] = None, set()
        elif role == "manager":
            state["manager"] = None
        elif role == "site_coordinator":
            state["site_coordinator"] = None
    if outcome.team_id is not None:
        state["team"] = outcome.team_id
    for person in outcome.people:
        if person.role == "technician":
            state["assignees"].add(person.person_id)
            state["assigned_to"] = state["assigned_to"] or person.person_id
        elif person.role == "manager":
            state["manager"] = state["manager"] or person.person_id
        elif person.role == "site_coordinator":
            state["site_coordinator"] = state["site_coordinator"] or person.person_id


def _ticket_final(state: dict[str, Any]) -> dict[str, Any]:
    team = {v: k for k, v in TEAM_IDS.items()}
    return {
        "team": team.get(state["team"]),
        "assigned_to": BACK.get(state["assigned_to"]),
        "manager": BACK.get(state["manager"]),
        "site_coordinator": BACK.get(state["site_coordinator"]),
        "assignees": sorted(BACK[p] for p in state["assignees"]),
    }


@pytest.mark.parametrize("case", CASES["ticket_cases"], ids=lambda c: c["name"])
def test_saved_sub_ticket_cases_choose_the_same_person(case, app_engine, tenant):  # type: ignore[no-untyped-def]
    declare_kinds()
    db = tenant_session(app_engine, tenant)
    try:
        scope = _setup(
            db, tenant, case, TICKET, apply="first", max_open=case.get("max_open")
        )
        loads = {PEOPLE[k]: v for k, v in (case.get("loads") or {}).items()}
        port = ports(_members(), loads)
        for number, step in enumerate(case["steps"]):
            state = _ticket_state(step["input"])
            facts = dict(step["facts"])
            request = RuleRequest(
                TICKET,
                f"{case['name']}/{number}",
                facts,
                state["team"],
                _ticket_people(state),
                frozenset(),
                at(100 + number),
            )
            outcome = assignment.propose(db, scope=scope, request=request, ports=port)
            _apply_ticket(state, outcome)
            expected_final = _expected("ticket", case, number, step)
            assert _comparable(case, _ticket_final(state)) == _comparable(
                case, expected_final
            ), (case["name"], number)
            expected = step["today"]["assignee"]
            if (
                (TICKET, case["name"], number)
                not in {(k[0], k[1], k[2]) for k in WANTED}
                and step["today"]["assigned"]
                and expected
                and step["today"]["target"] == "technician"
            ):
                assert PersonRole("technician", PEOPLE[expected]) in outcome.people
            if state["assigned_to"]:  # later tickets see this person's load
                port.loads.counts[state["assigned_to"]] = (
                    port.loads.counts.get(state["assigned_to"], 0) + 1
                )
    finally:
        db.rollback()
        db.close()


# -- projects ----------------------------------------------------------------


def _project_state(spec: dict[str, Any]) -> dict[str, Any]:
    m = spec.get("managers") or {}
    return {
        "team": None,
        "manager": _person(m.get("manager")),
        "project_manager": _person(m.get("project_manager")),
        "assistant": _person(spec.get("assistant") or m.get("assistant")),
        "tasks": [
            {
                "assigned_to": _person(t[0]) if t else None,
                "assignees": {_person(p) for p in t},
            }
            for t in spec.get("tasks") or []
        ],
    }


def _project_people(state: dict[str, Any]) -> tuple[PersonRole, ...]:
    held = []
    for role, key in (
        ("manager", "manager"),
        ("project_manager", "project_manager"),
        ("site_coordinator", "assistant"),
    ):
        if state[key]:
            held.append(PersonRole(role, state[key]))
    return tuple(held)  # task assignees are per task, not held by the project


def _apply_project(state: dict[str, Any], outcome) -> None:  # type: ignore[no-untyped-def]
    keys = {
        "manager": "manager",
        "project_manager": "project_manager",
        "site_coordinator": "assistant",
    }
    for role in outcome.clear_roles:
        if role in keys:
            state[keys[role]] = None
    if outcome.team_id is not None:
        state["team"] = outcome.team_id
    for person in outcome.people:
        if person.role in keys:
            state[keys[person.role]] = state[keys[person.role]] or person.person_id
        elif person.role == "technician":
            for task in state["tasks"]:
                task["assigned_to"] = task["assigned_to"] or person.person_id
                task["assignees"].add(person.person_id)


def _project_final(state: dict[str, Any]) -> dict[str, Any]:
    team = {v: k for k, v in TEAM_IDS.items()}
    return {
        "team": team.get(state["team"]),
        "manager": BACK.get(state["manager"]),
        "project_manager": BACK.get(state["project_manager"]),
        "assistant": BACK.get(state["assistant"]),
        "tasks": [
            {
                "assigned_to": BACK.get(t["assigned_to"]),
                "assignees": sorted(BACK[p] for p in t["assignees"]),
            }
            for t in state["tasks"]
        ],
    }


@pytest.mark.parametrize("case", CASES["project_cases"], ids=lambda c: c["name"])
def test_saved_sub_project_cases_give_the_same_people(case, app_engine, tenant):  # type: ignore[no-untyped-def]
    declare_kinds()
    db = tenant_session(app_engine, tenant)
    try:
        scope = _setup(db, tenant, case, PROJECT, apply="all")
        port = ports(_members())
        for number, step in enumerate(case["steps"]):
            state = _project_state(step["input"])
            facts = dict(step["facts"])
            request = RuleRequest(
                PROJECT,
                f"{case['name']}/{number}",
                facts,
                None,
                _project_people(state),
                frozenset(),
                at(100 + number),
            )
            outcome = assignment.propose(db, scope=scope, request=request, ports=port)
            _apply_project(state, outcome)
            assert _project_final(state) == _expected("project", case, number, step), (
                case["name"],
                number,
            )
    finally:
        db.rollback()
        db.close()


def test_every_wanted_difference_names_a_saved_case() -> None:
    names = {("ticket", c["name"]): len(c["steps"]) for c in CASES["ticket_cases"]}
    names |= {("project", c["name"]): len(c["steps"]) for c in CASES["project_cases"]}
    for kind, case, step in WANTED:
        assert step < names[(kind, case)], (kind, case)
    assert len(WANTED) == 3
    for d in WANTED.values():
        assert d["reason"]


def test_the_saved_cases_are_not_trivial() -> None:
    assert len(CASES["ticket_cases"]) >= 20 and len(CASES["project_cases"]) >= 10
    reasons = {s["today"]["reason"] for c in CASES["ticket_cases"] for s in c["steps"]}
    assert {
        "assigned",
        "group_assigned",
        "queue_fallback_team_assigned",
        "no_matching_rule",
        "already_assigned",
        "no_eligible_candidates",
    } <= reasons
