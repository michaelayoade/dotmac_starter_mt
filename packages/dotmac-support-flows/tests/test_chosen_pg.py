# ruff: noqa: F811, F401, RUF059
"""A person's choice is kept, in real staff saves: the save never fails, the
rest of the rule goes on, and the decision says what was kept."""

from __future__ import annotations

import uuid

from dotmac_support_flows import ticket_flow as tf
from dotmac_ticketing import TenantTicket, actions
from dotmac_ticketing.contracts import CreateTicket
from dotmac_ticketing.lifecycle import Priority, Status
from dotmac_workforce import RulePerson, SaveRule
from dotmac_workforce import reads as workforce_reads
from dotmac_workforce.assignment import SaveTeam, save_rule, save_team
from dotmac_workforce.contracts import Candidate
from sqlalchemy import select
from test_clocks_pg import _move
from test_facts_pg import NOW
from test_lock_order_pg import STAFF, admin, app, database, holds_all, world


def _rule(db, scope, name, **kw):
    kw.setdefault("subject_types", ("ticket",))
    kw.setdefault("priority", 10)
    kw.setdefault(
        "conditions",
        [{"field_key": "status", "operator": "equals", "value": "pending"}],
    )
    return save_rule(
        db, scope=scope, command=SaveRule(name=name, at=NOW, **kw), key=name
    )


def _open(db, scope, ports, **fields):
    return actions.open_ticket(
        db, scope=scope, actor=STAFF, holds=holds_all,
        command=CreateTicket(title="t", priority=Priority.MEDIUM, **fields),
        key=uuid.uuid4().hex, ports=ports,
    ).ticket  # fmt: skip


def _row(db, t):
    return db.scalar(
        select(TenantTicket)
        .where(TenantTicket.id == t.id)
        .execution_options(populate_existing=True)
    )


def _pend(db, scope, ports, t):
    db.refresh(t)
    return actions.move_ticket(
        db, scope=scope, actor=STAFF, holds=holds_all, ticket_id=t.id,
        expected_version=t.version, target=Status.PENDING,
        reason="awaiting_third_party", ports=ports,
    )  # fmt: skip


def _last(db, scope, t):
    return workforce_reads.decisions_for(
        db, scope=scope, subject_type="ticket", subject_reference=str(t.id)
    )[0]


def _outcomes(db, scope, t):
    return sorted(((o.person_id, o.code) for o in _last(db, scope, t).results), key=str)


def test_a_person_a_rule_put_on_gets_an_assigned_line(world):
    db, scope, ports, touches, _faults, north = world
    t = _open(db, scope, ports)  # the starting rule picks the person
    row = _row(db, t)
    assert _outcomes(db, scope, t) == [(row.assigned_to_id, "assigned")]
    db.rollback()


def test_a_team_rule_fills_the_team_and_keeps_the_hand_picked_person(world):
    db, scope, ports, touches, _faults, _north = world
    south = save_team(db, scope=scope, command=SaveTeam("south", "South"), key="s")
    _rule(
        db,
        scope,
        "pending to south",
        strategy="team_only",
        team_id=south,
        clear_earlier=True,
    )
    hand = uuid.uuid4()
    t = _open(db, scope, ports, assigned_to_id=hand)
    assert _row(db, t).assignee_source == "person"
    _pend(db, scope, ports, t)  # a staff save: it must not fail
    row = _row(db, t)
    assert row.assigned_to_id == hand and row.assignee_source == "person"
    assert row.assigned_team_id == south  # the rest of the rule went on
    db.rollback()


def test_a_rule_naming_another_technician_does_not_replace_the_person(world):
    db, scope, ports, touches, _faults, _north = world
    other = uuid.uuid4()
    _rule(
        db,
        scope,
        "name another",
        strategy="direct",
        people=(RulePerson("assignee", other),),
    )
    hand = uuid.uuid4()
    t = _open(db, scope, ports, assigned_to_id=hand)
    _pend(db, scope, ports, t)
    row = _row(db, t)
    assert row.assigned_to_id == hand
    notes = [n for tr in _last(db, scope, t).trace for n in tr.get("notes", ())]
    assert "kept_chosen:assignee" in notes  # the decision says it was kept
    db.rollback()


def test_a_person_chosen_by_a_rule_may_be_replaced_by_a_later_rule(world):
    db, scope, ports, touches, _faults, north = world
    south = save_team(db, scope=scope, command=SaveTeam("south2", "South"), key="s2")
    _rule(
        db, scope, "pending clears and goes south", strategy="team_only",
        team_id=south, clear_earlier=True,
    )  # fmt: skip
    t = _open(db, scope, ports)  # the starting rule picks someone
    first = _row(db, t)
    assert first.assignee_source == "rule" and first.assigned_to_id is not None
    picked = first.assigned_to_id
    _pend(db, scope, ports, t)
    again = _row(db, t)
    assert again.assigned_to_id != picked  # the rule's own pick was replaced
    db.rollback()


def test_a_refusal_from_the_module_never_stops_the_save(world, monkeypatch):
    """Even if a rule's outcome names a person where a person chose: the save
    goes through, the team is applied, the person stays."""
    from dotmac_workforce import PersonRole, RulesOutcome
    from dotmac_workforce import assignment as workforce_assignment

    db, scope, ports, touches, _faults, _north = world
    south = save_team(db, scope=scope, command=SaveTeam("south3", "South"), key="s3")
    hand, intruder = uuid.uuid4(), uuid.uuid4()
    t = _open(db, scope, ports, assigned_to_id=hand)

    real = workforce_assignment.propose

    def pushy(db_, *, scope, request, ports):
        out = real(db_, scope=scope, request=request, ports=ports)
        return RulesOutcome(
            "assigned",
            south,
            (PersonRole("assignee", intruder),),
            (),
            None,
            out.trace,
            out.decision_id,
        )

    monkeypatch.setattr(tf, "core_propose", pushy)
    _pend(db, scope, ports, t)
    row = _row(db, t)
    assert row.assigned_to_id == hand and row.assigned_team_id == south
    assert _outcomes(db, scope, t) == [(intruder, "kept_chosen")]
    db.rollback()


def test_a_rule_naming_someone_who_cannot_be_assigned_keeps_the_save_and_the_team(
    world, monkeypatch
):
    """Also when opening: the person is skipped, the rest of the rule goes on."""
    db, scope, ports, touches, _faults, north = world
    south = save_team(db, scope=scope, command=SaveTeam("south5", "South"), key="s5")
    barred = uuid.uuid4()
    _rule(
        db, scope, "names a barred person", strategy="direct", team_id=south,
        people=(RulePerson("assignee", barred),), conditions=[], priority=50,
    )  # fmt: skip
    real = ports.people.can_be_assigned
    monkeypatch.setattr(
        type(ports.people),
        "can_be_assigned",
        lambda self, db_, scope_, check: (
            check.person_id != barred and real(db_, scope_, check)
        ),
    )
    t = _open(db, scope, ports)  # opening must not fail
    row = _row(db, t)
    assert row.assigned_to_id != barred
    assert _outcomes(db, scope, t) == [(barred, "skipped_not_assignable")]
    db.rollback()


def test_a_stale_version_or_another_refusal_is_not_swallowed(world, monkeypatch):
    from dotmac_kernel.exceptions import ConflictError
    from dotmac_ticketing import actions as ticket_actions

    db, scope, ports, touches, _faults, _north = world
    t = _open(db, scope, ports)

    def refuse(*a, **k):
        raise ConflictError("ticket is already assigned to someone else")

    monkeypatch.setattr(tf, "core_assign", refuse)
    south = save_team(db, scope=scope, command=SaveTeam("south6", "South"), key="s6")
    _rule(db, scope, "to south", strategy="team_only", team_id=south)
    import pytest

    with pytest.raises(ConflictError):
        _pend(db, scope, ports, t)
    db.rollback()


def test_a_role_a_rule_set_may_be_replaced_but_one_a_person_set_may_not(world):
    from dotmac_ticketing import TicketActor, people

    db, scope, ports, touches, _faults, _north = world
    t = _open(db, scope, ports)
    rule = TicketActor("rule", ref="rules")

    def add(actor, who):
        db.refresh(t)
        people.add_person(
            db, scope=scope, actor=actor, holds=holds_all, ticket_id=t.id,
            expected_version=t.version, role="helper", person_id=who, ports=ports,
        )  # fmt: skip
        return touches.flow._read(db, scope, t.id).chosen_by_person

    assert "helper" not in add(
        rule, uuid.uuid4()
    )  # a rule's: a later rule may replace it
    assert "helper" in add(STAFF, uuid.uuid4())  # a person's: kept
    db.rollback()


def test_a_team_a_rule_set_is_recorded_as_the_rules(world):
    db, scope, ports, touches, _faults, _north = world
    south = save_team(db, scope=scope, command=SaveTeam("south7", "South"), key="s7")
    _rule(db, scope, "to south7", strategy="team_only", team_id=south)
    t = _open(db, scope, ports)
    _pend(db, scope, ports, t)
    row = _row(db, t)
    assert row.assigned_team_id == south and row.team_source == "rule"
    db.rollback()
