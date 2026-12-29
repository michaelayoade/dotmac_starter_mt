"""Assignment rules on PostgreSQL: turns, weights, availability, limits, tests
that save nothing, a person's own choice, and two requests at once."""

from __future__ import annotations

from sqlalchemy.exc import DBAPIError
from dotmac_kernel.idempotency import IdempotencyConflict
from sqlalchemy.exc import IntegrityError
import threading
import time
import uuid

import pytest
from assignment_support import (
    PRIORITY,
    PROJECT,
    TICKET,
    TICKET_KIND,
    at,
    declare_kinds,
    ports,
    uid,
)
from conftest import add_tenant, tenant_session
from dotmac_kernel.cache import TenantScope
from dotmac_workforce import (
    AssignmentPorts,
    Candidate,
    ChangeMember,
    ImportTurn,
    InvalidRule,
    PersonRole,
    RecordOutcome,
    RemoveMember,
    RulePerson,
    RuleRequest,
    RuleView,
    SaveAssignmentSettings,
    SaveRule,
    SaveTeam,
    StaleVersion,
    SubjectKind,
    UnknownFact,
    WorkforceCandidates,
    assignment,
    reads,
    register_subject_kinds,
)
from sqlalchemy import text

TEAM = uid("team")
P = sorted((uid(f"person/{n}") for n in range(1, 6)), key=str)

_preview = assignment.preview_rules


@pytest.fixture(autouse=True)
def _kinds() -> None:
    declare_kinds()


def _settings(db, scope, kind=TICKET, **kw):  # type: ignore[no-untyped-def]
    values = {"enabled": True} | kw
    assignment.save_assignment_settings(
        db,
        scope=scope,
        command=SaveAssignmentSettings(kind, at(0), **values),
        expected_version=0,
    )


def _rule(db, scope, name="r", **kw) -> uuid.UUID:  # type: ignore[no-untyped-def]
    values = {
        "strategy": "round_robin",
        "team_id": TEAM,
        "subject_types": (TICKET,),
        "pick_role": "technician",
    } | kw
    when = values.pop("at", at(1))
    conds = values.get("conditions")
    if isinstance(conds, dict):  # {fact: [values]} -> list of "in" conditions
        values["conditions"] = [
            {"field_key": k, "operator": "in", "value": v} for k, v in conds.items()
        ]
    return assignment.save_rule(
        db,
        scope=scope,
        command=SaveRule(name=name, at=when, **values),
        key=f"key/{name}/{uuid.uuid4()}",
    )


def _request(
    facts=None, team=TEAM, people=(), chosen=frozenset(), ref="T-1", kind=TICKET
) -> RuleRequest:  # type: ignore[no-untyped-def]
    return RuleRequest(
        kind, ref, facts or {}, team, tuple(people), frozenset(chosen), at(50)
    )


def _picks(db, scope, port, n: int, **kw) -> list[uuid.UUID]:  # type: ignore[no-untyped-def]
    out = []
    for i in range(n):
        outcome = assignment.propose(
            db, scope=scope, request=_request(ref=f"T-{i}", **kw), ports=port
        )
        assert len(outcome.people) == 1
        out.append(outcome.people[0].person_id)
    return out


def _team(*members: Candidate) -> dict:  # type: ignore[type-arg]
    return {TEAM: list(members)}


def _start(engine, tenant):  # type: ignore[no-untyped-def]
    return tenant_session(engine, tenant), TenantScope(tenant)


def test_round_robin_first_when_last_has_left(app_engine, tenant) -> None:  # type: ignore[no-untyped-def]
    db, scope = _start(app_engine, tenant)
    _settings(db, scope)
    rule = _rule(db, scope)
    assignment.import_turn(db, scope=scope, command=ImportTurn(rule, uid("gone"), 1))
    port = ports(_team(*(Candidate(p) for p in P[:3])))
    assert _picks(db, scope, port, 4) == [P[0], P[1], P[2], P[0]]
    db.rollback()


def test_weight_two_gets_two_in_a_row(app_engine, tenant) -> None:  # type: ignore[no-untyped-def]
    db, scope = _start(app_engine, tenant)
    _settings(db, scope)
    _rule(db, scope)
    port = ports(
        _team(
            Candidate(P[0], True, 2), Candidate(P[1], True, 1), Candidate(P[2], True, 3)
        )
    )
    assert _picks(db, scope, port, 7) == [P[0], P[0], P[1], P[2], P[2], P[2], P[0]]
    db.rollback()


def test_unavailable_is_skipped(app_engine, tenant) -> None:  # type: ignore[no-untyped-def]
    db, scope = _start(app_engine, tenant)
    _settings(db, scope)
    _rule(db, scope)
    port = ports(
        _team(
            Candidate(P[0], False),
            Candidate(P[1], True, 0),
            Candidate(P[2]),
            Candidate(P[3]),
        )
    )
    assert _picks(db, scope, port, 3) == [P[2], P[3], P[2]]
    db.rollback()


def test_nobody_available_gives_the_team_only(app_engine, tenant) -> None:  # type: ignore[no-untyped-def]
    db, scope = _start(app_engine, tenant)
    _settings(db, scope)
    _rule(db, scope)
    port = ports(_team(Candidate(P[0], False)))
    outcome = assignment.propose(
        db, scope=scope, request=_request(team=None), ports=port
    )
    assert (outcome.outcome, outcome.team_id, outcome.people) == ("team_only", TEAM, ())
    db.rollback()


def test_max_open_is_inclusive(app_engine, tenant) -> None:  # type: ignore[no-untyped-def]
    db, scope = _start(app_engine, tenant)
    _settings(db, scope, max_open=2)
    _rule(db, scope)
    port = ports(_team(*(Candidate(p) for p in P[:3])), {P[0]: 2, P[1]: 3, P[2]: 0})
    assert _picks(db, scope, port, 3) == [P[0], P[2], P[0]]  # 2 stays, 3 is out
    db.rollback()


def test_a_rule_limit_beats_the_setting(app_engine, tenant) -> None:  # type: ignore[no-untyped-def]
    db, scope = _start(app_engine, tenant)
    _settings(db, scope, max_open=0)
    _rule(db, scope, max_open=5)
    port = ports(_team(Candidate(P[0])), {P[0]: 4})
    assert _picks(db, scope, port, 1) == [P[0]]
    db.rollback()


def test_least_loaded_tie(app_engine, tenant) -> None:  # type: ignore[no-untyped-def]
    db, scope = _start(app_engine, tenant)
    _settings(db, scope)
    _rule(db, scope, strategy="least_loaded")
    port = ports(_team(*(Candidate(p) for p in P[:3])), {P[0]: 4, P[1]: 1, P[2]: 1})
    assert _picks(db, scope, port, 1) == [P[1]]  # lowest id on a tie
    db.rollback()


def test_missing_fact_does_not_match(app_engine, tenant) -> None:  # type: ignore[no-untyped-def]
    db, scope = _start(app_engine, tenant)
    _settings(db, scope)
    _rule(db, scope, conditions={"channel": ["north"]})
    port = ports(_team(Candidate(P[0])))
    for facts in ({}, {"channel": None}, {"channel": ""}, {"channel": "south"}):
        outcome = assignment.propose(
            db, scope=scope, request=_request(facts), ports=port
        )
        assert outcome.outcome == "no_rule", facts
    hit = assignment.propose(
        db, scope=scope, request=_request({"channel": " NORTH "}), ports=port
    )
    assert hit.outcome == "assigned"
    tags = _rule(db, scope, "tags", conditions={"tags": ["vip"]}, priority=5)
    tagged = assignment.propose(
        db, scope=scope, request=_request({"tags": ["x", "VIP"]}), ports=port
    )
    assert tagged.rule_id == tags  # tags match on any
    db.rollback()


def test_undeclared_fact_is_refused(app_engine, tenant) -> None:  # type: ignore[no-untyped-def]
    db, scope = _start(app_engine, tenant)
    _settings(db, scope)
    with pytest.raises(UnknownFact):
        _rule(db, scope, conditions={"colour": ["red"]})
    with pytest.raises(UnknownFact):  # declared for tickets, not for projects
        _rule(
            db, scope, conditions={"category": ["x"]}, subject_types=(TICKET, PROJECT)
        )
    with pytest.raises(UnknownFact):
        assignment.propose(
            db, scope=scope, request=_request({"colour": "red"}), ports=ports({})
        )
    with pytest.raises(UnknownFact):
        assignment.save_assignment_settings(
            db,
            scope=scope,
            command=SaveAssignmentSettings(PROJECT, at(0), True, rerun_facts=("nope",)),
            expected_version=0,
        )
    with pytest.raises(InvalidRule):  # an empty list would mean "anything"
        _rule(db, scope, conditions={"channel": []})
    db.rollback()


def test_person_choice_is_kept(app_engine, tenant) -> None:  # type: ignore[no-untyped-def]
    db, scope = _start(app_engine, tenant)
    _settings(db, scope)
    _rule(
        db,
        scope,
        "clear",
        strategy="team_only",
        clear_earlier=True,
        team_id=uid("other"),
        conditions={"channel": ["north"]},
        priority=10,
    )
    _rule(db, scope, "pool", priority=1)
    port = ports(_team(Candidate(P[0])))
    held = (PersonRole("technician", P[3]), PersonRole("manager", P[4]))
    out = assignment.propose(
        db,
        scope=scope,
        request=_request({"channel": "north"}, people=held, chosen={"technician"}),
        ports=port,
    )
    assert out.clear_roles == ("manager",)  # the technician was chosen by a person
    free = assignment.propose(
        db,
        scope=scope,
        request=_request(
            {"channel": "north"}, people=held, chosen={"technician", "manager"}
        ),
        ports=port,
    )
    assert free.clear_roles == ()
    # a pooled rule never fills a role a person chose
    pooled = assignment.propose(
        db,
        scope=scope,
        request=_request({}, people=held[:1], chosen={"technician"}),
        ports=port,
    )
    assert pooled.people == ()
    db.rollback()


def _counts(db) -> tuple:  # type: ignore[no-untyped-def,type-arg]
    return (
        db.execute(
            text("SELECT count(*) FROM mod_workforce.assignment_decisions")
        ).scalar(),
        tuple(
            db.execute(
                text(
                    "SELECT rule_id, last_person_id, given "
                    "FROM mod_workforce.assignment_rule_turns ORDER BY rule_id"
                )
            ).all()
        ),
    )


def test_rule_test_saves_nothing(app_engine, tenant) -> None:  # type: ignore[no-untyped-def]
    db, scope = _start(app_engine, tenant)
    _rule(db, scope)  # rules are switched off for the kind: testing still works
    port = ports(_team(*(Candidate(p) for p in P[:3])))
    before = _counts(db)
    for _ in range(3):
        trace = _preview(db, scope=scope, request=_request(), ports=port)
        assert [t.result for t in trace] == ["assigned"]
        picked = [c.person_id for c in trace[0].candidates if c.picked]
        assert picked == [P[0]]  # the turn did not move between tests
    assert _counts(db) == before
    assert (
        assignment.propose(db, scope=scope, request=_request(), ports=port).outcome
        == "disabled"
    )
    assert _counts(db) == before
    draft = RuleView(
        uid("draft"),
        "draft",
        (TICKET,),
        9,
        {},
        TEAM,
        "least_loaded",
        False,
        False,
        None,
        True,
        1,
        "technician",
        (),
        at(0),
    )
    trace = _preview(
        db, scope=scope, request=_request(), ports=port, candidate_rules=[draft]
    )
    assert [t.rule_name for t in trace] == ["draft"]
    assert _counts(db) == before
    db.rollback()


def test_lowest_priority_rule_runs_last(app_engine, tenant) -> None:  # type: ignore[no-untyped-def]
    db, scope = _start(app_engine, tenant)
    _settings(db, scope)
    manager, tech = P[3], P[4]
    last = _rule(
        db,
        scope,
        "channel",
        strategy="direct",
        priority=-100,
        conditions={"channel": ["east"]},
        people=(RulePerson("manager", manager), RulePerson("technician", tech)),
        everyone_on_team=True,
    )
    pool = _rule(db, scope, "pool", priority=0, conditions={"channel": ["east"]})
    port = ports(_team(Candidate(P[0]), Candidate(P[1])))
    first = assignment.propose(
        db, scope=scope, request=_request({"channel": "east"}), ports=port
    )
    assert (
        first.rule_id == pool
    )  # a higher priority rule that gives a person goes first
    assert [t.rule_name for t in first.trace] == ["pool", "channel"]
    view = reads.rule(db, scope=scope, rule_id=pool)
    assignment.set_rule_active(
        db, scope=scope, rule_id=pool, active=False, expected_version=view.version
    )
    second = assignment.propose(
        db, scope=scope, request=_request({"channel": "east"}, team=None), ports=port
    )
    assert second.rule_id == last and second.team_id == TEAM
    assert {(p.role, p.person_id) for p in second.people} == {
        ("manager", manager),
        ("technician", tech),
        ("technician", P[0]),
        ("technician", P[1]),
    }
    db.rollback()


def test_decision_explains_itself(app_engine, tenant) -> None:  # type: ignore[no-untyped-def]
    db, scope = _start(app_engine, tenant)
    _settings(db, scope, max_open=1)
    skipped = _rule(
        db, scope, "north only", priority=9, conditions={"channel": ["north"]}
    )
    used = _rule(db, scope, "pool", priority=1)
    port = ports(
        _team(
            Candidate(P[0], False),
            Candidate(P[1]),
            Candidate(P[2]),
            Candidate(P[3], True, 0),
        ),
        {P[1]: 7},
    )
    outcome = assignment.propose(
        db, scope=scope, request=_request({"channel": "south"}), ports=port
    )
    assert outcome.rule_id == used and outcome.people == (
        PersonRole("technician", P[2]),
    )
    (decision,) = reads.decisions_for(
        db, scope=scope, subject_type=TICKET, subject_reference="T-1"
    )
    assert (decision.outcome, decision.rule_id, decision.rule_version) == (
        "assigned",
        used,
        1,
    )
    assert decision.people == (PersonRole("technician", P[2]),)
    assert decision.facts == {"channel": "south"}
    why = {t["rule_id"]: (t["matched"], t["why"]) for t in decision.trace}
    assert why[str(skipped)] == (False, "condition:channel:not_matched")
    assert why[str(used)] == (True, "assigned")
    by_person = {c["person_id"]: c for c in decision.candidates}
    assert by_person[str(P[0])]["excluded"] == "unavailable"
    assert by_person[str(P[1])]["excluded"] == "over_limit"
    assert by_person[str(P[1])]["open_count"] == 7
    assert by_person[str(P[3])]["excluded"] == "weight_zero"
    assert by_person[str(P[2])]["picked"] is True
    db.rollback()


def _committed_rule(engine, tenant):  # type: ignore[no-untyped-def]
    setup, scope = _start(engine, tenant)
    _settings(setup, scope)
    _rule(setup, scope)
    setup.commit()
    setup.close()
    return scope


def test_two_tickets_at_once_take_two_turns(app_engine, tenant) -> None:  # type: ignore[no-untyped-def]
    scope = _committed_rule(app_engine, tenant)
    port = ports(_team(*(Candidate(p) for p in P[:3])))
    first_has_turn, release_first = threading.Event(), threading.Event()
    results: dict[str, uuid.UUID] = {}
    order: list[str] = []

    def first() -> None:
        db = tenant_session(app_engine, tenant)
        out = assignment.propose(db, scope=scope, request=_request(ref="A"), ports=port)
        results["a"] = out.people[0].person_id
        order.append("a decided")
        first_has_turn.set()
        release_first.wait(10)
        order.append("a commits")
        db.commit()
        db.close()

    def second() -> None:
        db = tenant_session(app_engine, tenant)
        out = assignment.propose(db, scope=scope, request=_request(ref="B"), ports=port)
        order.append("b decided")
        results["b"] = out.people[0].person_id
        db.commit()
        db.close()

    t1 = threading.Thread(target=first)
    t1.start()
    first_has_turn.wait(10)
    t2 = threading.Thread(target=second)
    t2.start()
    time.sleep(1.0)
    assert "b decided" not in order  # the second request waits for the turn row
    release_first.set()
    t1.join(15)
    t2.join(15)
    assert {results["a"], results["b"]} == {P[0], P[1]}
    assert order == ["a decided", "a commits", "b decided"]


def test_many_at_once_never_repeat_a_turn(app_engine, tenant) -> None:  # type: ignore[no-untyped-def]
    scope = _committed_rule(app_engine, tenant)
    port = ports(_team(*(Candidate(p) for p in P[:5])))
    picked: list[uuid.UUID] = []
    lock = threading.Lock()

    def work(n: int) -> None:
        db = tenant_session(app_engine, tenant)
        out = assignment.propose(
            db, scope=scope, request=_request(ref=f"M-{n}"), ports=port
        )
        db.commit()
        db.close()
        with lock:
            picked.append(out.people[0].person_id)

    threads = [threading.Thread(target=work, args=(n,)) for n in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert sorted(picked, key=str) == sorted(P[:5] * 2, key=str)  # two full rounds


def test_a_second_tenant_sees_nothing(app_engine, admin_engine, tenant) -> None:  # type: ignore[no-untyped-def]
    db, scope = _start(app_engine, tenant)
    _settings(db, scope)
    _rule(db, scope)
    assignment.propose(
        db, scope=scope, request=_request(), ports=ports(_team(Candidate(P[0])))
    )
    db.commit()
    db.close()
    other = add_tenant(admin_engine, "other")
    spy = tenant_session(app_engine, other)
    for table in (
        "assignment_rules",
        "assignment_settings",
        "assignment_decisions",
        "assignment_rule_turns",
    ):
        assert (
            spy.execute(
                text(f"SELECT count(*) FROM mod_workforce.{table}")  # noqa: S608
            ).scalar()
            == 0
        )
    # row security refuses a foreign tenant row
    with pytest.raises(DBAPIError, match="row-level security"):
        spy.execute(
            text(
                "INSERT INTO mod_workforce.assignment_settings "
                "(id, tenant_id, subject_type) "
                "VALUES (gen_random_uuid(), :t, 'x')"
            ),
            {"t": tenant},
        )
    spy.rollback()
    spy.close()


def test_decisions_are_append_only_for_the_app_role(app_engine, tenant) -> None:  # type: ignore[no-untyped-def]
    for statement in (
        "UPDATE mod_workforce.assignment_decisions SET outcome = 'x'",
        "DELETE FROM mod_workforce.assignment_decisions",
    ):
        db, scope = _start(app_engine, tenant)
        _settings(db, scope)
        _rule(db, scope)
        assignment.propose(
            db, scope=scope, request=_request(), ports=ports(_team(Candidate(P[0])))
        )
        with pytest.raises(DBAPIError, match="permission denied"):
            db.execute(text(statement))
        db.rollback()
        db.close()


def test_decisions_are_append_only_for_every_role_and_go_with_the_tenant(
    app_engine, admin_engine
) -> None:  # type: ignore[no-untyped-def]
    gone = add_tenant(admin_engine, "gone-decisions")
    db, scope = _start(app_engine, gone)
    _decided(db, scope)
    db.commit()
    db.close()
    for sql in (
        "UPDATE mod_workforce.assignment_decisions SET outcome = 'x'",
        "DELETE FROM mod_workforce.assignment_decisions",
        "TRUNCATE mod_workforce.assignment_decisions, mod_workforce.assignment_outcomes",
    ):
        owner = tenant_session(admin_engine, gone)
        with pytest.raises(DBAPIError, match="append-only"):
            owner.execute(text(sql))
        owner.rollback()
        owner.close()
    with admin_engine.begin() as c:
        assert {
            r[0]
            for r in c.execute(
                text(
                    "SELECT tgname FROM pg_trigger WHERE tgrelid = "
                    "'mod_workforce.assignment_decisions'::regclass"
                )
            )
        } >= {"assignment_decisions_append_only", "assignment_decisions_no_truncate"}
        assert (
            c.execute(
                text("DELETE FROM public.tenants WHERE id = :t"), {"t": gone}
            ).rowcount
            == 1
        )
        assert (
            c.execute(
                text(
                    "SELECT count(*) FROM mod_workforce.assignment_decisions "
                    "WHERE tenant_id = :t"
                ),
                {"t": gone},
            ).scalar()
            == 0
        )


def test_create_once_per_key_and_versions(app_engine, tenant) -> None:  # type: ignore[no-untyped-def]
    db, scope = _start(app_engine, tenant)
    command = SaveRule(
        name="a",
        strategy="round_robin",
        at=at(1),
        team_id=TEAM,
        subject_types=(TICKET,),
        pick_role="technician",
    )
    one = assignment.save_rule(db, scope=scope, command=command, key="k1")
    assert assignment.save_rule(db, scope=scope, command=command, key="k1") == one
    assert len(reads.rules(db, scope=scope)) == 1
    other = SaveRule(
        name="b",
        strategy="round_robin",
        at=at(1),
        subject_types=(TICKET,),
        pick_role="technician",
    )
    with pytest.raises(IdempotencyConflict, match=r"(?i)key|fingerprint|different|idempot"):
        assignment.save_rule(db, scope=scope, command=other, key="k1")
    with pytest.raises(InvalidRule):
        assignment.save_rule(db, scope=scope, command=command)  # creating needs a key
    changed = SaveRule(
        name="a2",
        strategy="direct",
        at=at(2),
        rule_id=one,
        subject_types=(TICKET,),
        people=(RulePerson("technician", P[0]),),
    )
    assignment.save_rule(db, scope=scope, command=changed, expected_version=1)
    view = reads.rule(db, scope=scope, rule_id=one)
    assert (view.name, view.version, [p.person_id for p in view.people]) == (
        "a2",
        2,
        [P[0]],
    )
    with pytest.raises(StaleVersion):
        assignment.save_rule(db, scope=scope, command=changed, expected_version=1)
    with pytest.raises(StaleVersion):
        assignment.set_rule_active(
            db, scope=scope, rule_id=one, active=False, expected_version=1
        )
    assignment.set_rule_active(
        db, scope=scope, rule_id=one, active=False, expected_version=2
    )
    assert reads.rules(db, scope=scope, active=True) == []
    assert reads.settings(db, scope=scope, subject_type=TICKET).version == 0
    _settings(db, scope, apply="all", rerun_facts=("priority",))
    saved = reads.settings(db, scope=scope, subject_type=TICKET)
    assert (saved.enabled, saved.apply, saved.version) == (True, "all", 1)
    assert reads.should_rerun(saved, ["priority"]) and not reads.should_rerun(
        saved, ["channel"]
    )
    with pytest.raises(StaleVersion):  # created at 0 again: someone saved already
        _settings(db, scope)
    db.rollback()


def test_members_teams_and_the_candidate_port(app_engine, tenant) -> None:  # type: ignore[no-untyped-def]
    db, scope = _start(app_engine, tenant)
    team = assignment.save_team(
        db, scope=scope, command=SaveTeam("ops", "Ops"), key="t1"
    )
    assert (
        assignment.save_team(db, scope=scope, command=SaveTeam("ops", "Ops"), key="t1")
        == team
    )
    members = [(P[0], True, 2), (P[1], False, 1), (P[2], True, 1)]
    for n, (person, available, weight) in enumerate(members):
        assignment.change_member(
            db,
            scope=scope,
            command=ChangeMember(team, str(person), at(n), "tech", available, weight),
        )
    assignment.change_member(
        db, scope=scope, command=ChangeMember(team, "not-a-person-id", at(9))
    )
    with pytest.raises(InvalidRule):
        assignment.change_member(
            db, scope=scope, command=ChangeMember(team, "x", at(9), weight=101)
        )
    assignment.remove_member(
        db, scope=scope, command=RemoveMember(team, str(P[2]), at(10))
    )
    found = WorkforceCandidates().members(db, scope, team)
    assert {(c.person_id, c.available, c.weight) for c in found} == {
        (P[0], True, 2),
        (P[1], False, 1),
    }
    assert (
        len(reads.members(db, scope=scope, team_id=team)) == 3
    )  # the non-id member too
    _settings(db, scope)
    _rule(db, scope, team_id=team)
    live = AssignmentPorts(WorkforceCandidates(), ports({}).loads)
    out = assignment.propose(db, scope=scope, request=_request(team=team), ports=live)
    assert out.people == (PersonRole("technician", P[0]),)
    version = reads.teams(db, scope=scope)[0].version
    assignment.save_team(
        db,
        scope=scope,
        command=SaveTeam("ops", "Operations", team_id=team),
        expected_version=version,
    )
    with pytest.raises(StaleVersion):
        assignment.save_team(
            db,
            scope=scope,
            command=SaveTeam("ops", "Again", team_id=team),
            expected_version=version,
        )
    db.rollback()


def test_a_changed_declaration_is_refused() -> None:
    register_subject_kinds(TICKET_KIND)  # same again: fine
    with pytest.raises(InvalidRule):
        register_subject_kinds(SubjectKind("ticket", facts=(PRIORITY,)))


def test_a_rule_that_does_not_decide_takes_no_turn(app_engine, tenant) -> None:  # type: ignore[no-untyped-def]
    db, scope = _start(app_engine, tenant)
    _settings(db, scope)
    _rule(
        db,
        scope,
        "team first",
        strategy="team_only",
        priority=10,
        team_id=uid("other"),
        conditions={"channel": ["north"]},
    )
    pooled = _rule(db, scope, "pool", priority=1)
    port = ports(_team(*(Candidate(p) for p in P[:3])))
    for ref in ("A", "B"):
        out = assignment.propose(
            db, scope=scope, request=_request({"channel": "north"}, ref=ref), ports=port
        )
        assert out.outcome == "team_only" and out.people == ()
        assert [t.result for t in out.trace] == ["team_only", "not_reached"]
    held = db.execute(
        text(
            "SELECT last_person_id, given "
            "FROM mod_workforce.assignment_rule_turns WHERE rule_id = :r"
        ),
        {"r": pooled},
    ).all()
    assert [tuple(r) for r in held] == [(None, 0)]  # its position never moved
    assert _picks(db, scope, port, 1) == [P[0]]  # nobody lost their place
    db.rollback()


def test_a_member_that_cannot_be_chosen_is_named_in_the_trace(
    app_engine, tenant
) -> None:  # type: ignore[no-untyped-def]
    db, scope = _start(app_engine, tenant)
    team = assignment.save_team(
        db, scope=scope, command=SaveTeam("ops", "Ops"), key="t"
    )
    assignment.change_member(
        db, scope=scope, command=ChangeMember(team, str(P[0]), at(1))
    )
    assignment.change_member(
        db, scope=scope, command=ChangeMember(team, "legacy-login-7", at(2))
    )
    _settings(db, scope)
    _rule(db, scope, team_id=team)
    live = AssignmentPorts(WorkforceCandidates(), ports({}).loads)
    out = assignment.propose(db, scope=scope, request=_request(team=team), ports=live)
    assert out.people == (PersonRole("technician", P[0]),)
    assert out.trace[0].notes == ("unusable_member:legacy-login-7:not_a_person_id",)
    (decision,) = reads.decisions_for(
        db, scope=scope, subject_type=TICKET, subject_reference="T-1"
    )
    assert decision.trace[0]["notes"] == [
        "unusable_member:legacy-login-7:not_a_person_id"
    ]
    assert not hasattr(assignment, "test_rules")
    db.rollback()


# -- review fixes ------------------------------------------------------------


def _live(db, scope, auto_assign=True, active=True, members=()):  # type: ignore[no-untyped-def]
    code = f"ops-{uuid.uuid4().hex[:6]}"
    team = assignment.save_team(
        db, scope=scope, command=SaveTeam(code, "Ops"), key=f"t{uuid.uuid4()}"
    )
    for n, person in enumerate(members):
        assignment.change_member(
            db, scope=scope, command=ChangeMember(team, str(person), at(n))
        )
    if not (auto_assign and active):
        version = next(t.version for t in reads.teams(db, scope=scope) if t.id == team)
        assignment.save_team(
            db,
            scope=scope,
            command=SaveTeam(
                code, "Ops", auto_assign=auto_assign, active=active, team_id=team
            ),
            expected_version=version,
        )
    return team


def test_an_inactive_team_or_one_with_auto_assign_off_gets_no_work(
    app_engine, tenant
) -> None:  # type: ignore[no-untyped-def]
    db, scope = _start(app_engine, tenant)
    _settings(db, scope)
    live = AssignmentPorts(WorkforceCandidates(), ports({}).loads)
    for kwargs in ({"active": False}, {"auto_assign": False}):
        team = _live(db, scope, members=(P[0],), **kwargs)
        assert WorkforceCandidates().members(db, scope, team) == []
        _rule(db, scope, team_id=team, name=f"r{len(kwargs)}{kwargs}")
        out = assignment.propose(
            db, scope=scope, request=_request(team=None), ports=live
        )
        assert out.people == ()
    db.rollback()


def test_a_team_chosen_by_a_person_is_kept(app_engine, tenant) -> None:  # type: ignore[no-untyped-def]
    from dotmac_workforce import CHOSEN_TEAM

    db, scope = _start(app_engine, tenant)
    _settings(db, scope)
    _rule(
        db,
        scope,
        "scoped",
        strategy="team_only",
        team_id=uid("other"),
        priority=9,
        conditions={"channel": ["north"]},
    )
    _rule(db, scope, "pool", priority=1, team_id=uid("third"))
    port = ports({uid("third"): [Candidate(P[0], False)]})
    own = _request({"channel": "north"}, team=TEAM, chosen={CHOSEN_TEAM})
    assert assignment.propose(db, scope=scope, request=own, ports=port).team_id is None
    mine = _request({}, team=TEAM, chosen={CHOSEN_TEAM})
    assert assignment.propose(db, scope=scope, request=mine, ports=port).team_id is None
    free = _request({"channel": "north"}, team=TEAM)
    assert assignment.propose(db, scope=scope, request=free, ports=port).team_id == uid(
        "other"
    )
    db.rollback()


def test_a_role_the_kind_keeps_below_the_subject_is_never_cleared(
    app_engine, tenant
) -> None:  # type: ignore[no-untyped-def]
    db, scope = _start(app_engine, tenant)
    _settings(db, scope, PROJECT, apply="all")
    _rule(
        db,
        scope,
        "tech",
        strategy="direct",
        subject_types=(PROJECT,),
        priority=9,
        people=(RulePerson("technician", P[0]),),
    )
    _rule(
        db,
        scope,
        "clear",
        strategy="team_only",
        clear_earlier=True,
        subject_types=(PROJECT,),
        priority=1,
        team_id=uid("other"),
    )
    out = assignment.propose(
        db, scope=scope, request=_request(kind=PROJECT, team=None), ports=ports({})
    )
    assert out.people == (PersonRole("technician", P[0]),) and out.clear_roles == ()
    db.rollback()


def test_clear_earlier_is_refused_where_it_would_be_ignored(app_engine, tenant) -> None:  # type: ignore[no-untyped-def]
    db, scope = _start(app_engine, tenant)
    for strategy in ("direct", "round_robin", "least_loaded"):
        with pytest.raises(
            InvalidRule, match="clear_earlier only applies to a team_only"
        ):
            _rule(
                db,
                scope,
                strategy=strategy,
                clear_earlier=True,
                people=(RulePerson("technician", P[0]),),
            )
    with pytest.raises(InvalidRule, match="everyone_on_team"):
        _rule(db, scope, strategy="team_only", everyone_on_team=True)
    db.rollback()


def test_import_accepts_past_members_of_a_closed_team_and_runs_twice(
    app_engine, tenant
) -> None:  # type: ignore[no-untyped-def]
    from dotmac_workforce import ImportMember, ImportRule

    db, scope = _start(app_engine, tenant)
    team = _live(db, scope, active=False)
    past = ImportMember(team, str(P[0]), at(1), left_at=at(5))
    assignment.import_member(db, scope=scope, command=past)
    assignment.import_member(db, scope=scope, command=past)
    assert reads.members(db, scope=scope, team_id=team) == []
    rule = ImportRule(
        SaveRule(
            name="old",
            strategy="round_robin",
            at=at(1),
            subject_types=(TICKET,),
            pick_role="technician",
        ),
        uid("imp"),
        at(1),
    )
    assert assignment.import_rule(
        db, scope=scope, command=rule
    ) == assignment.import_rule(db, scope=scope, command=rule)
    assert len(reads.rules(db, scope=scope)) == 1
    db.rollback()


def test_turn_rows_are_locked_in_rule_id_order(app_engine, tenant, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    db, scope = _start(app_engine, tenant)
    _settings(db, scope)
    ids = [
        _rule(db, scope, f"r{n}", priority=n, at=at(n)) for n in range(4)
    ]  # priority order differs
    seen: list[list[uuid.UUID]] = []
    original = assignment._LockedTurns.prelock

    def spy(self, rule_ids):  # type: ignore[no-untyped-def]
        original(self, rule_ids)
        seen.append(list(self.order))

    monkeypatch.setattr(assignment._LockedTurns, "prelock", spy)
    assignment.propose(
        db, scope=scope, request=_request(), ports=ports(_team(Candidate(P[0])))
    )
    assert seen == [sorted(ids, key=str)]
    db.rollback()


def test_positions_stay_in_the_order_given_and_a_single_role_holds_one(
    app_engine, tenant
) -> None:  # type: ignore[no-untyped-def]
    db, scope = _start(app_engine, tenant)
    rid = _rule(
        db,
        scope,
        strategy="direct",
        people=(RulePerson("technician", P[0], 1), RulePerson("technician", P[1], 0)),
    )
    view = reads.rule(db, scope=scope, rule_id=rid)
    assert [(p.person_id, p.position) for p in view.people] == [(P[1], 0), (P[0], 1)]
    with pytest.raises(InvalidRule, match="one person at a time"):
        _rule(
            db,
            scope,
            "two",
            strategy="direct",
            people=(RulePerson("manager", P[0]), RulePerson("manager", P[1])),
        )
    db.rollback()


def test_pick_role_is_required_and_has_no_default(app_engine, tenant) -> None:  # type: ignore[no-untyped-def]
    db, scope = _start(app_engine, tenant)
    assert SaveRule(name="x", strategy="direct", at=at(1)).pick_role is None
    for strategy in ("round_robin", "least_loaded"):
        with pytest.raises(InvalidRule, match="pick_role is required"):
            _rule(db, scope, strategy=strategy, pick_role=None)
    with pytest.raises(InvalidRule, match="pick_role is required"):
        _rule(db, scope, strategy="direct", pick_role=None, everyone_on_team=True)
    _rule(
        db,
        scope,
        strategy="direct",
        pick_role=None,
        people=(RulePerson("manager", P[0]),),
    )
    db.rollback()


def test_a_direct_rule_naming_someone_who_left_skips_them_and_says_so(
    app_engine, tenant
) -> None:  # type: ignore[no-untyped-def]
    db, scope = _start(app_engine, tenant)
    _settings(db, scope)
    team = _live(db, scope)
    assignment.change_member(
        db, scope=scope, command=ChangeMember(team, str(P[0]), at(1))
    )
    assignment.change_member(
        db, scope=scope, command=ChangeMember(team, str(P[1]), at(1))
    )
    assignment.remove_member(
        db, scope=scope, command=RemoveMember(team, str(P[1]), at(2))
    )
    _rule(
        db,
        scope,
        strategy="direct",
        pick_role=None,
        team_id=None,
        people=(RulePerson("technician", P[0]), RulePerson("technician", P[1])),
    )
    silent = AssignmentPorts(WorkforceCandidates(), ports({}).loads)
    # no answer from the application: nobody counts as left,
    # whatever old memberships say
    out = assignment.propose(
        db, scope=scope, request=_request(team=None, ref="A"), ports=silent
    )
    assert {p.person_id for p in out.people} == {P[0], P[1]} and out.trace[
        0
    ].notes == ()
    # the application says who has left (a manager who left one team is still staff)
    told = AssignmentPorts(
        WorkforceCandidates(left=lambda db_, sc, ids: [i for i in ids if i == P[1]]),
        ports({}).loads,
    )
    out = assignment.propose(
        db, scope=scope, request=_request(team=None, ref="B"), ports=told
    )
    assert out.people == (PersonRole("technician", P[0]),)
    assert out.trace[0].notes == (f"skipped_person:{P[1]}:left",)
    db.rollback()


def test_downgrade_refuses_while_rules_or_decisions_exist(admin_engine) -> None:  # type: ignore[no-untyped-def]
    from conftest import (
        DB_NAME,
        _migration_lock,
        alembic_config,
        drop_database,
        make_database,
        superuser_url,
    )
    from sqlalchemy import create_engine as make_engine

    from alembic import command

    superuser, name = superuser_url(), f"{DB_NAME}_down"
    admin_url, _ = make_database(name, superuser)
    try:
        config = alembic_config(admin_url)
        with _migration_lock():
            command.upgrade(config, "heads")
        admin = make_engine(admin_url)
        owner = add_tenant(admin)
        with admin.begin() as c:
            c.execute(
                text(
                    "INSERT INTO mod_workforce.assignment_rules "
                    "(id, tenant_id, name, strategy) "
                    "VALUES (gen_random_uuid(), :t, 'r', 'direct')"
                ),
                {"t": owner},
            )
        with _migration_lock(), pytest.raises(RuntimeError, match="holds rows"):
            command.downgrade(config, "wf_0001_workforce")
        admin.dispose()
    finally:
        drop_database(name, superuser)


def test_a_clearing_rule_for_another_team_clears_nobody_when_a_person_chose_the_team(
    app_engine, tenant
) -> None:  # type: ignore[no-untyped-def]
    from dotmac_workforce import CHOSEN_TEAM

    db, scope = _start(app_engine, tenant)
    _settings(db, scope)
    _rule(
        db,
        scope,
        "clear",
        strategy="team_only",
        clear_earlier=True,
        team_id=uid("other"),
        priority=9,
    )
    held = (PersonRole("technician", P[3]), PersonRole("manager", P[4]))
    chosen = assignment.propose(
        db,
        scope=scope,
        request=_request(people=held, chosen={CHOSEN_TEAM}),
        ports=ports({}),
    )
    assert (chosen.team_id, chosen.clear_roles, chosen.people) == (None, (), ())
    same = assignment.propose(
        db,
        scope=scope,
        request=_request(team=uid("other"), people=held, chosen={CHOSEN_TEAM}),
        ports=ports({}),
    )
    assert same.clear_roles == (
        "manager",
        "technician",
    )  # the chosen team is this rule's own
    db.rollback()


def test_an_unknown_word_in_chosen_is_refused(app_engine, tenant) -> None:  # type: ignore[no-untyped-def]
    db, scope = _start(app_engine, tenant)
    _settings(db, scope)
    for word in ("team", "colour"):
        with pytest.raises(InvalidRule, match="chosen_by_person"):
            assignment.propose(
                db, scope=scope, request=_request(chosen={word}), ports=ports({})
            )
        with pytest.raises(InvalidRule, match="chosen_by_person"):
            _preview(db, scope=scope, request=_request(chosen={word}), ports=ports({}))
    db.rollback()


def test_decision_keeps_facts_as_sent_and_a_copy_of_the_rule(
    app_engine, tenant
) -> None:  # type: ignore[no-untyped-def]
    db, scope = _start(app_engine, tenant)
    _settings(db, scope)
    conds = [
        {"field_key": "place", "operator": "in", "value": ["NG-FC"]},
        {"field_key": "tags", "operator": "is_empty", "value": None},
    ]
    rule = _rule(db, scope, "fct", conditions=conds)
    port = ports(_team(Candidate(P[0])))
    sent = {
        "priority": "HIGH",
        "place": ["NG-FC-X1", "NG-FC", "NG"],
        "channel": " Email ",
    }
    outcome = assignment.propose(db, scope=scope, request=_request(sent), ports=port)
    assert outcome.rule_id == rule
    (decision,) = reads.decisions_for(
        db, scope=scope, subject_type=TICKET, subject_reference="T-1"
    )
    assert list(decision.facts) == ["priority", "place", "channel"]  # same order
    assert dict(decision.facts) == sent  # not sorted, not lower-cased, path kept
    (copy,) = decision.rules
    assert copy["id"] == str(rule) and copy["version"] == 1 and copy["name"] == "fct"
    assert copy["conditions"] == conds and copy["strategy"] == "round_robin"
    assert set(copy) >= {
        "subject_types",
        "priority",
        "team_id",
        "pick_role",
        "everyone_on_team",
        "clear_earlier",
        "max_open",
        "people",
    }
    # the saved rule changes later; the decision still shows what acted
    view = reads.rule(db, scope=scope, rule_id=rule)
    assignment.save_rule(
        db,
        scope=scope,
        command=SaveRule(
            name="fct2",
            strategy="round_robin",
            team_id=TEAM,
            pick_role="technician",
            subject_types=(TICKET,),
            at=at(5),
            rule_id=rule,
        ),
        expected_version=view.version,
    )
    (again,) = reads.decisions_for(
        db, scope=scope, subject_type=TICKET, subject_reference="T-1"
    )
    assert again.rules[0]["name"] == "fct" and again.rules[0]["conditions"] == conds
    db.rollback()


def test_every_condition_is_judged_and_traced(app_engine, tenant) -> None:  # type: ignore[no-untyped-def]
    db, scope = _start(app_engine, tenant)
    _settings(db, scope)
    conds = [
        {"field_key": "priority", "operator": "in", "value": ["high"]},
        {"field_key": "tags", "operator": "in", "value": ["vip"]},
        {"field_key": "channel", "operator": "not_equals", "value": "email"},
    ]
    _rule(db, scope, "multi", conditions=conds)
    port = ports(_team(Candidate(P[0])))
    request = _request({"priority": "high", "tags": ["home"]})
    (trace,) = assignment.preview_rules(db, scope=scope, request=request, ports=port)
    assert not trace.matched and trace.why == "condition:tags:not_matched"
    assert [(c["field_key"], c["operator"], c["result"]) for c in trace.conditions] == [
        ("priority", "in", "matched"),
        ("tags", "in", "not_matched"),
        ("channel", "not_equals", "missing"),
    ]
    outcome = assignment.propose(db, scope=scope, request=request, ports=port)
    (decision,) = reads.decisions_for(
        db, scope=scope, subject_type=TICKET, subject_reference="T-1"
    )
    assert decision.trace[0]["conditions"][2]["result"] == "missing"
    assert outcome.outcome == "no_rule" and decision.rules == ()
    db.rollback()


def test_a_place_path_and_a_category_path_match_on_the_whole_path(
    app_engine, tenant
) -> None:  # type: ignore[no-untyped-def]
    db, scope = _start(app_engine, tenant)
    _settings(db, scope)
    lagos = _rule(
        db,
        scope,
        "lagos",
        priority=5,
        conditions=[{"field_key": "place", "operator": "in", "value": ["NG-LA"]}],
    )
    other = _rule(
        db,
        scope,
        "not lagos",
        priority=1,
        conditions=[{"field_key": "place", "operator": "not_in", "value": ["NG-LA"]}],
    )
    port = ports(_team(Candidate(P[0])))
    got = assignment.propose(
        db, scope=scope, request=_request({"place": ["D1", "NG-LA", "NG"]}), ports=port
    )
    assert got.rule_id == lagos
    elsewhere = assignment.propose(
        db,
        scope=scope,
        request=_request({"place": ["NG-FC", "NG"]}, ref="T-2"),
        ports=port,
    )
    assert elsewhere.rule_id == other
    none = assignment.propose(
        db, scope=scope, request=_request({}, ref="T-3"), ports=port
    )
    assert (
        none.outcome == "no_rule"
    )  # "everywhere except Lagos" skips a ticket with no place
    db.rollback()


@pytest.mark.parametrize(
    ("conditions", "code", "index"),
    [
        (
            [{"field_key": "region", "operator": "in", "value": ["x"]}],
            "condition_field_undeclared",
            0,
        ),
        (
            [
                {"field_key": "channel", "operator": "equals", "value": "a"},
                {"field_key": "tags", "operator": "equals", "value": "a"},
            ],
            "condition_operator_unsupported",
            1,
        ),
        (
            [{"field_key": "channel", "operator": "in", "value": []}],
            "condition_value_empty",
            0,
        ),
        ("channel", "condition_invalid", None),
        (
            [{"field_key": "channel", "operator": "equals", "value": "a"}] * 21,
            "conditions_too_many",
            None,
        ),
    ],
)
def test_refusals_carry_code_and_position(
    app_engine, tenant, conditions, code, index
) -> None:  # type: ignore[no-untyped-def]
    db, scope = _start(app_engine, tenant)
    _settings(db, scope)
    with pytest.raises(InvalidRule) as caught:
        _rule(db, scope, conditions=conditions)
    assert (caught.value.code, caught.value.index) == (code, index)
    db.rollback()


def test_saving_stores_the_cleaned_form_and_known_values(app_engine, tenant) -> None:  # type: ignore[no-untyped-def]
    db, scope = _start(app_engine, tenant)
    _settings(db, scope)
    rule = _rule(
        db,
        scope,
        conditions=[
            {
                "field_key": "priority",
                "operator": "in",
                "value": [" HIGH ", "high", "Urgent"],
            },
            {"field_key": "team", "operator": "equals", "value": str(TEAM).upper()},
        ],
    )
    view = reads.rule(db, scope=scope, rule_id=rule)
    assert [dict(c) for c in view.conditions] == [
        {"field_key": "priority", "operator": "in", "value": ["high", "urgent"]},
        {"field_key": "team", "operator": "equals", "value": str(TEAM)},
    ]
    with pytest.raises(InvalidRule) as caught:
        _rule(
            db,
            scope,
            "p",
            conditions=[{"field_key": "place", "operator": "in", "value": ["NG-XX"]}],
            known_values={"place": ["NG", "NG-FC"]},
        )
    assert caught.value.code == "condition_value_unknown"
    db.rollback()


def test_a_fact_of_the_wrong_kind_never_stops_a_save(app_engine, tenant) -> None:  # type: ignore[no-untyped-def]
    db, scope = _start(app_engine, tenant)
    _settings(db, scope)
    _rule(
        db,
        scope,
        conditions=[
            {"field_key": "channel", "operator": "not_equals", "value": "email"}
        ],
    )
    port = ports(_team(Candidate(P[0])))
    outcome = assignment.propose(
        db, scope=scope, request=_request({"channel": 7}), ports=port
    )
    assert outcome.outcome == "no_rule"
    (decision,) = reads.decisions_for(
        db, scope=scope, subject_type=TICKET, subject_reference="T-1"
    )
    assert decision.trace[0]["conditions"][0]["result"] == "invalid"
    assert decision.facts == {"channel": 7}
    db.rollback()


def test_the_facts_are_kept_in_the_order_sent_in_postgres(app_engine, tenant) -> None:  # type: ignore[no-untyped-def]
    db, scope = _start(app_engine, tenant)
    _settings(db, scope)
    _rule(db, scope)
    port = ports(_team(Candidate(P[0])))
    sent = {"tags": ["b", "A"], "channel": "x", "priority": "low", "place": ["Z", "A"]}
    assignment.propose(db, scope=scope, request=_request(sent), ports=port)
    db.flush()
    db.expire_all()
    (decision,) = reads.decisions_for(
        db, scope=scope, subject_type=TICKET, subject_reference="T-1"
    )
    assert list(decision.facts) == ["tags", "channel", "priority", "place"]
    db.rollback()


def _odd_values():  # type: ignore[no-untyped-def]
    import datetime as dt

    return {
        "UUID": uuid.UUID(int=7),
        "datetime": dt.datetime(2026, 1, 1, tzinfo=dt.UTC),
        "bytes": b"vip",
        "float": float("nan"),
        "inf": float("inf"),
        "dict": {"a": 1},
    }


@pytest.mark.parametrize("name", ["UUID", "datetime", "bytes", "float", "inf", "dict"])
def test_a_fact_that_cannot_be_stored_never_stops_the_save(
    app_engine, tenant, name
) -> None:  # type: ignore[no-untyped-def]
    db, scope = _start(app_engine, tenant)
    _settings(db, scope)
    _rule(
        db,
        scope,
        conditions=[
            {"field_key": "channel", "operator": "not_equals", "value": "email"}
        ],
    )
    port = ports(_team(Candidate(P[0])))
    odd = _odd_values()[name]
    outcome = assignment.propose(
        db, scope=scope, request=_request({"channel": odd}), ports=port
    )
    assert outcome.outcome == "no_rule"
    db.flush()
    db.expire_all()
    (decision,) = reads.decisions_for(
        db, scope=scope, subject_type=TICKET, subject_reference="T-1"
    )
    assert decision.trace[0]["conditions"][0]["result"] == "invalid"
    stored = decision.facts["channel"]
    assert stored == {"unreadable_type": type(odd).__name__}  # only the type is named
    db.rollback()


def test_a_set_is_stored_and_judged_as_a_sorted_list(app_engine, tenant) -> None:  # type: ignore[no-untyped-def]
    db, scope = _start(app_engine, tenant)
    _settings(db, scope)
    rule = _rule(
        db,
        scope,
        conditions=[{"field_key": "tags", "operator": "in", "value": ["vip"]}],
    )
    port = ports(_team(Candidate(P[0])))
    for number, tags in enumerate((frozenset({"vip", "a"}), {"b", "VIP", "a"})):
        out = assignment.propose(
            db,
            scope=scope,
            request=_request({"tags": tags}, ref=f"S-{number}"),
            ports=port,
        )
        assert out.rule_id == rule
    (decision,) = reads.decisions_for(
        db, scope=scope, subject_type=TICKET, subject_reference="S-1"
    )
    assert decision.facts["tags"] == ["VIP", "a", "b"]
    db.rollback()


def test_text_lists_numbers_booleans_and_null_are_kept_as_sent(
    app_engine, tenant
) -> None:  # type: ignore[no-untyped-def]
    db, scope = _start(app_engine, tenant)
    _settings(db, scope)
    _rule(db, scope)
    port = ports(_team(Candidate(P[0])))
    sent = {
        "channel": 7,
        "status": True,
        "tags": ["b", "A"],
        "place": None,
        "priority": 2.5,
    }
    assignment.propose(db, scope=scope, request=_request(sent), ports=port)
    db.flush()
    db.expire_all()
    (decision,) = reads.decisions_for(
        db, scope=scope, subject_type=TICKET, subject_reference="T-1"
    )
    assert dict(decision.facts) == sent
    db.rollback()


def test_preview_also_survives_odd_facts(app_engine, tenant) -> None:  # type: ignore[no-untyped-def]
    db, scope = _start(app_engine, tenant)
    _settings(db, scope)
    _rule(
        db,
        scope,
        conditions=[{"field_key": "channel", "operator": "equals", "value": "x"}],
    )
    port = ports(_team(Candidate(P[0])))
    (trace,) = assignment.preview_rules(
        db, scope=scope, request=_request({"channel": uuid.UUID(int=1)}), ports=port
    )
    assert trace.conditions[0]["result"] == "invalid"
    db.rollback()


def test_a_role_a_person_chose_is_named_in_the_trace_and_the_reason_stays(
    app_engine, tenant
) -> None:  # type: ignore[no-untyped-def]
    db, scope = _start(app_engine, tenant)
    _settings(db, scope)
    _rule(
        db,
        scope,
        "direct",
        strategy="direct",
        people=(RulePerson("technician", P[0]),),
        everyone_on_team=True,
    )
    held = (PersonRole("technician", P[3]),)
    out = assignment.propose(
        db,
        scope=scope,
        request=_request({}, people=held, chosen={"technician"}),
        ports=ports(_team(Candidate(P[0]))),
    )
    assert out.people == ()
    (trace,) = out.trace
    assert trace.notes == ("kept_chosen:technician",)
    assert trace.why == "already_assigned"  # not "people_left": nobody left
    db.rollback()


# -- what really happened after a decision ------------------------------------


def _decided(db, scope):  # type: ignore[no-untyped-def]
    _settings(db, scope)
    _rule(db, scope)
    assignment.propose(
        db, scope=scope, request=_request(), ports=ports(_team(Candidate(P[0])))
    )
    (decision,) = reads.decisions_for(
        db, scope=scope, subject_type=TICKET, subject_reference="T-1"
    )
    return decision


def test_propose_returns_the_id_of_the_decision_it_recorded(
    app_engine, tenant
) -> None:  # type: ignore[no-untyped-def]
    db, scope = _start(app_engine, tenant)
    _settings(db, scope)
    _rule(db, scope)
    out = assignment.propose(
        db, scope=scope, request=_request(), ports=ports(_team(Candidate(P[0])))
    )
    (decision,) = reads.decisions_for(
        db, scope=scope, subject_type=TICKET, subject_reference="T-1"
    )
    assert out.decision_id == decision.id
    db.rollback()
    db.close()


def test_an_outcome_line_may_be_about_a_team_and_names_one_or_the_other(
    app_engine, tenant
) -> None:  # type: ignore[no-untyped-def]
    db, scope = _start(app_engine, tenant)
    decision = _decided(db, scope)
    for n, code in enumerate(("team_refused", "team_kept_chosen")):
        assignment.record_outcome(
            db,
            scope=scope,
            command=RecordOutcome(decision.id, None, code, at(60 + n), team_id=TEAM),
            key=f"t-{code}",
        )
    (seen,) = reads.decisions_for(
        db, scope=scope, subject_type=TICKET, subject_reference="T-1"
    )
    assert [(o.person_id, o.team_id, o.code) for o in seen.results] == [
        (None, TEAM, "team_refused"),
        (None, TEAM, "team_kept_chosen"),
    ]
    for person, team, code in (
        (P[0], TEAM, "team_refused"),  # both
        (None, None, "assigned"),  # neither
        (P[0], None, "team_refused"),  # a team code about a person
        (None, TEAM, "assigned"),  # a person code about a team
    ):
        with pytest.raises(InvalidRule):
            assignment.record_outcome(
                db,
                scope=scope,
                command=RecordOutcome(decision.id, person, code, at(61), team_id=team),
                key=f"bad-{person}-{team}-{code}",
            )
    db.rollback()
    db.close()


def test_the_table_itself_refuses_a_line_about_both_or_neither(
    app_engine, tenant, admin_engine
) -> None:  # type: ignore[no-untyped-def]
    db, scope = _start(app_engine, tenant)
    decision = _decided(db, scope)
    db.commit()
    for person, team in ((P[0], TEAM), (None, None)):
        owner = tenant_session(admin_engine, tenant)
        with pytest.raises(IntegrityError, match="ck_assignment_outcomes_one_subject"):
            owner.execute(
                text(
                    "INSERT INTO mod_workforce.assignment_outcomes "
                    "(id, tenant_id, decision_id, person_id, team_id, code, at, "
                    "created_at, updated_at) VALUES (gen_random_uuid(), :t, :d, "
                    ":p, :m, 'assigned', now(), now(), now())"
                ),
                {"t": tenant, "d": decision.id, "p": person, "m": team},
            )
        owner.rollback()
        owner.close()
    db.close()


def test_an_outcome_line_is_written_once_per_attempt_and_shown_with_the_decision(
    app_engine, tenant
) -> None:  # type: ignore[no-untyped-def]
    db, scope = _start(app_engine, tenant)
    decision = _decided(db, scope)
    command = RecordOutcome(decision.id, P[0], "skipped_not_assignable", at(60))
    first = assignment.record_outcome(db, scope=scope, command=command, key="a-1")
    again = assignment.record_outcome(db, scope=scope, command=command, key="a-1")
    assert first == again  # the same attempt: one line
    later = assignment.record_outcome(
        db,
        scope=scope,
        command=RecordOutcome(decision.id, P[0], "kept_chosen", at(61)),
        key="a-2",
    )
    assert later != first
    (seen,) = reads.decisions_for(
        db, scope=scope, subject_type=TICKET, subject_reference="T-1"
    )
    assert [(o.person_id, o.code) for o in seen.results] == [
        (P[0], "skipped_not_assignable"),
        (P[0], "kept_chosen"),
    ]
    with pytest.raises(InvalidRule):  # fixed codes: no free text
        assignment.record_outcome(
            db,
            scope=scope,
            command=RecordOutcome(decision.id, P[0], "he was away", at(62)),
            key="a-3",
        )
    with pytest.raises(InvalidRule):  # an unknown decision
        assignment.record_outcome(
            db,
            scope=scope,
            command=RecordOutcome(uuid.uuid4(), P[0], "kept_chosen", at(62)),
            key="a-4",
        )
    db.rollback()


def test_outcome_lines_are_append_only_isolated_and_go_with_the_tenant(
    app_engine, admin_engine
) -> None:  # type: ignore[no-untyped-def]
    gone = add_tenant(admin_engine, "gone")
    db, scope = _start(app_engine, gone)
    decision = _decided(db, scope)
    assignment.record_outcome(
        db,
        scope=scope,
        command=RecordOutcome(decision.id, P[0], "assigned", at(60)),
        key="g-1",
    )
    db.commit()
    db.close()
    other = add_tenant(admin_engine, "spy")
    spy = tenant_session(app_engine, other)
    assert (
        spy.execute(
            text("SELECT count(*) FROM mod_workforce.assignment_outcomes")
        ).scalar()
        == 0
    )
    spy.close()
    for sql in (
        "UPDATE mod_workforce.assignment_outcomes SET code = 'kept_chosen'",
        "DELETE FROM mod_workforce.assignment_outcomes",
        "TRUNCATE mod_workforce.assignment_outcomes",
    ):
        owner = tenant_session(admin_engine, gone)
        with pytest.raises(DBAPIError, match="append-only"):
            owner.execute(text(sql))
        owner.rollback()
        owner.close()
    with admin_engine.begin() as c:
        assert (
            c.execute(
                text("DELETE FROM public.tenants WHERE id = :t"), {"t": gone}
            ).rowcount
            == 1
        )
