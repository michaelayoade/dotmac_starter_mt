"""The order in which a ticket's save takes the rows other saves also want.

Real PostgreSQL, the five real owners, the application's side as fakes. Every
SQL statement of a save is classified (a write or ``FOR UPDATE`` on one of the
five contended tables) and the first touch of each is compared with
``LOCK_ORDER``: ticket, clock, turn, escalation, rating.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from dotmac_kernel.permissions import PermissionCatalogue, install_permissions
from dotmac_operational_escalations import (
    STARTING_SEVERITIES,
    DraftPolicyVersion,
    EscalationPorts,
    clear_escalation_ports,
    install_escalation_ports,
)
from dotmac_operational_escalations import (
    SavePolicy as EscSavePolicy,
)
from dotmac_operational_escalations.service import (
    activate_policy_version,
    draft_policy_version,
    set_severities,
)
from dotmac_operational_escalations.service import (
    save_policy as save_escalation_policy,
)
from dotmac_response_obligations import (
    ObligationKind,
    ObligationPorts,
    SetTarget,
    clear_obligation_ports,
    install_obligation_ports,
    set_target,
)
from dotmac_response_obligations import (
    SavePolicy as ClockSavePolicy,
)
from dotmac_response_obligations import (
    save_policy as save_clock_policy,
)
from dotmac_support_flows import (
    LOCK_ORDER,
    FlowConfig,
    FlowPorts,
    TicketFlow,
    standard_facts,
)
from dotmac_surveys import SaveRatingSettings
from dotmac_surveys.ratings import save_rating_settings
from dotmac_ticketing import (
    CORE_REASONS,
    NO_GUARD,
    CreateTicket,
    Priority,
    Status,
    TicketActor,
    TicketingPorts,
    actions,
    clear_ticketing_ports,
    install_ticketing_ports,
    register_reasons,
)
from dotmac_ticketing.contracts import TicketEdit
from dotmac_workforce import (
    AssignmentPorts,
    Candidate,
    SaveAssignmentSettings,
    SaveRule,
    SaveTeam,
    SubjectKind,
    clear_subject_kinds,
    register_subject_kinds,
)
from dotmac_workforce.assignment import (
    save_assignment_settings,
    save_rule,
    save_team,
)
from fakes import Facts, Faults, Participants, People, Recorder, Wake
from flows_support import (
    add_tenant,
    alembic_config,
    scratch_database,
    tenant_session,
)
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine

from alembic import command

NOW = datetime(2030, 1, 1, tzinfo=UTC)
STAFF = TicketActor.staff(uuid.uuid5(uuid.NAMESPACE_URL, "made-up/staff"))
PERSONS = [uuid.uuid5(uuid.NAMESPACE_URL, f"made-up/p{i}") for i in range(2)]

_TABLES = {
    "tickets": "ticket",
    "sla_clocks": "clock",
    "assignment_rule_turns": "turn",
    "escalation_instances": "escalation",
    "survey_invitations": "rating",
}


def holds_all(_: str) -> bool:
    return True


def _table(s: str) -> str | None:
    m = re.search(r"(?:update|insert into|from)\s+(?:\w+\.)?(\w+)", s)
    return m.group(1) if m else None


def classify(sql: str) -> str | None:
    s = " ".join(sql.lower().split())
    m = re.match(r"(?:update|insert into)\s+(?:\w+\.)?(\w+)", s)
    if m and m.group(1) in _TABLES:
        # a new row is taken by the one who writes it; no other save can want it
        return (
            _TABLES[m.group(1)]
            if m.group(1) == "tickets" or s.startswith("update")
            else None
        )
    if " for update" in s:
        m = re.search(r"\bfrom\s+(?:\w+\.)?(\w+)", s)
        if m and m.group(1) in _TABLES:
            return _TABLES[m.group(1)]
    return None


@pytest.fixture(scope="module")
def database() -> Iterator[tuple[str, str]]:
    with scratch_database() as (_, admin_url, app_url):
        command.upgrade(alembic_config(admin_url), "heads")
        yield admin_url, app_url


@pytest.fixture(scope="module")
def admin(database) -> Iterator[Engine]:  # type: ignore[no-untyped-def]
    engine = create_engine(database[0])
    yield engine
    engine.dispose()


@pytest.fixture(scope="module")
def app(database) -> Iterator[Engine]:  # type: ignore[no-untyped-def]
    engine = create_engine(database[1], pool_size=4)
    yield engine
    engine.dispose()


class Touches:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine
        self.order: list[str] = []
        self.fresh: set[str] = set()
        event.listen(engine, "before_cursor_execute", self._see)

    def _see(self, conn, cursor, statement, params, context, executemany):  # type: ignore[no-untyped-def]
        s = " ".join(statement.lower().split())
        kind = classify(statement)
        if s.startswith("insert into") and _table(s) in (
            "sla_clocks",
            "escalation_instances",
            "survey_invitations",
        ):
            # a row made in this save cannot be contended: later writes to the
            # same table are not counted unless an older row was locked first
            self.fresh.add(_table(s))
        if kind is None or kind in self.order:
            return
        if _table(s) in self.fresh and not s.startswith("insert"):
            return
        self.order.append(kind)

    def take(self) -> list[str]:
        out, self.order = self.order, []
        self.fresh = set()
        return out

    def close(self) -> None:
        event.remove(self.engine, "before_cursor_execute", self._see)


@pytest.fixture
def world(admin: Engine, app: Engine):  # type: ignore[no-untyped-def]
    register_reasons(CORE_REASONS)
    install_permissions(PermissionCatalogue([]))
    tenant = add_tenant(admin, "order")
    db = tenant_session(app, tenant)
    from dotmac_kernel.cache import TenantScope

    scope = TenantScope(tenant)
    config = FlowConfig()
    clear_subject_kinds()
    install_escalation_ports(EscalationPorts(events=_Events()))
    install_obligation_ports(ObligationPorts(events=_Events()))
    register_subject_kinds(
        SubjectKind(
            "ticket",
            facts=standard_facts(("low", "medium", "high")),
            single_roles=frozenset({"assignee"}),
            roles=frozenset({"assignee", "helper"}),
        )
    )
    # a clock that retargets, one default target
    pid = save_clock_policy(
        db,
        scope=scope,
        command=ClockSavePolicy("ticket", "Tickets", "ticket", retarget_on_change=True),
        expected_version=None,
    )
    set_target(
        db,
        scope=scope,
        command=SetTarget(
            pid, ObligationKind.RESOLUTION, target_seconds=3600, match_kind="default"
        ),
    )
    # escalations for the two moments a ticket raises
    for code, trigger in (
        ("created", config.created_trigger),
        ("status", config.status_trigger),
    ):
        epid = save_escalation_policy(
            db,
            scope=scope,
            command=EscSavePolicy(code, code, "ticket", trigger),
            expected_version=None,
        )
        version = draft_policy_version(
            db, scope=scope, command=DraftPolicyVersion(epid, 1, ("EMAIL",))
        )
        activate_policy_version(db, scope=scope, version_id=version.id, at=NOW)
    set_severities(db, scope=scope, words=STARTING_SEVERITIES)
    save_rating_settings(
        db, scope=scope, command=SaveRatingSettings(enabled=True, subjects=("ticket",))
    )
    team = save_team(db, scope=scope, command=SaveTeam("north", "North"), key="team")
    save_assignment_settings(
        db,
        scope=scope,
        command=SaveAssignmentSettings(
            "ticket", NOW, enabled=True, rerun_facts=("priority",)
        ),
        expected_version=0,
    )
    save_rule(
        db,
        scope=scope,
        command=SaveRule(
            name="north",
            strategy="round_robin",
            at=NOW,
            subject_types=("ticket",),
            team_id=team,
            pick_role="assignee",
        ),
        key="rule",
    )
    faults, wake, recorder, facts = Faults(), Wake(), Recorder(), Facts()
    members = _Members({team: [Candidate(p) for p in PERSONS]})
    flows = FlowPorts(
        assignment=AssignmentPorts(
            candidates=members,
            loads=_Loads(),
        ),
        facts=facts,
        wake=wake,
        participants=Participants(),
        faults=faults,
    )
    flow = TicketFlow(config, flows, holds=holds_all)
    ports = TicketingPorts(
        people=People(),
        recorder=recorder,
        guard=NO_GUARD,
        next_number=lambda *_: f"T-{uuid.uuid4().hex[:6]}",
        observers=(flow,),
        roles=("helper",),
    )
    install_ticketing_ports(ports)
    db.commit()
    db.execute(
        text("SELECT set_config('app.current_tenant', :t, true)"), {"t": str(tenant)}
    )
    touches = Touches(app)
    touches.facts, touches.members = facts, members  # type: ignore[attr-defined]
    touches.policy_id, touches.flow = pid, flow  # type: ignore[attr-defined]
    yield db, scope, ports, touches, faults, team
    touches.close()
    clear_escalation_ports()
    clear_obligation_ports()
    clear_ticketing_ports()
    clear_subject_kinds()
    db.rollback()
    db.close()


class _Events:
    def emit(self, db, scope, event):  # type: ignore[no-untyped-def]
        pass


class _Members:
    def __init__(self, teams) -> None:  # type: ignore[no-untyped-def]
        self.teams = teams

    def members(self, db, scope, team_id):  # type: ignore[no-untyped-def]
        return list(self.teams.get(team_id, ()))


class _Loads:
    def open_counts(self, db, scope, subject_type, person_ids):  # type: ignore[no-untyped-def]
        return dict.fromkeys(person_ids, 0)


def _in_order(touched: list[str]) -> bool:
    ranks = [LOCK_ORDER.index(t) for t in touched]
    return ranks == sorted(ranks) and len(set(ranks)) == len(ranks)


def test_every_save_takes_rows_in_the_fixed_order(world) -> None:  # type: ignore[no-untyped-def]
    db, scope, ports, touches, faults, _team = world
    seen: dict[str, list[str]] = {}

    def step(name: str, act):  # type: ignore[no-untyped-def]
        touches.take()
        result = act()
        db.flush()
        seen[name] = touches.take()
        assert _in_order(seen[name]), (name, seen[name])
        return result

    ticket = step(
        "open",
        lambda: (
            actions.open_ticket(
                db,
                scope=scope,
                actor=STAFF,
                holds=holds_all,
                command=CreateTicket(
                    title="t", priority=Priority.MEDIUM, requested_by_id=uuid.uuid4()
                ),
                key=uuid.uuid4().hex,
                ports=ports,
            ).ticket
        ),
    )
    ticket = step(
        "priority",
        lambda: actions.edit_ticket(
            db,
            scope=scope,
            actor=STAFF,
            holds=holds_all,
            ticket_id=ticket.id,
            expected_version=ticket.version,
            edit=TicketEdit(priority=Priority.URGENT),
            ports=ports,
        ),
    )
    ticket = step(
        "resolve",
        lambda: actions.move_ticket(
            db,
            scope=scope,
            actor=STAFF,
            holds=holds_all,
            ticket_id=ticket.id,
            expected_version=ticket.version,
            target=Status.RESOLVED,
            ports=ports,
        ),
    )
    ticket = step(
        "close",
        lambda: actions.move_ticket(
            db,
            scope=scope,
            actor=STAFF,
            holds=holds_all,
            ticket_id=ticket.id,
            expected_version=ticket.version,
            target=Status.CLOSED,
            ports=ports,
        ),
    )
    step(
        "reopen",
        lambda: actions.move_ticket(
            db,
            scope=scope,
            actor=STAFF,
            holds=holds_all,
            ticket_id=ticket.id,
            expected_version=ticket.version,
            target=Status.OPEN,
            ports=ports,
        ),
    )

    # not vacuous: the parts that can contend were really reached
    assert "turn" in seen["open"] and "ticket" in seen["open"]
    assert seen["priority"][:3] == ["ticket", "clock", "turn"]
    # a staff move reruns the rules too (today's behaviour): the turn comes
    # before the escalation, as the order says
    assert seen["resolve"][:4] == ["ticket", "clock", "turn", "escalation"]
    assert "rating" in seen["reopen"]
    assert not faults.rows, [(f.kind, f.code) for f in faults.rows.values()]


def test_the_order_is_one_list_with_five_names() -> None:
    assert LOCK_ORDER == ("ticket", "clock", "turn", "escalation", "rating")


def test_the_classifier_sees_what_it_should() -> None:
    assert classify("UPDATE mod_tkt.tickets SET version=1 WHERE id=1") == "ticket"
    assert classify("SELECT x FROM mod_sla.sla_clocks WHERE a FOR UPDATE") == "clock"
    assert classify("INSERT INTO mod_surveys.survey_invitations (a) VALUES (1)") is None
    assert classify("INSERT INTO mod_tkt.tickets (a) VALUES (1)") == "ticket"
    assert classify("SELECT 1") is None


def test_auto_assign_takes_the_ticket_row_before_the_clock(world) -> None:  # type: ignore[no-untyped-def]
    """A save locks the ticket first; the application's own "auto assign" must
    too, or the two wait on each other."""
    db, scope, ports, touches, _faults, _team = world
    ticket = actions.open_ticket(
        db, scope=scope, actor=STAFF, holds=holds_all,
        command=CreateTicket(title="t", priority=Priority.MEDIUM),
        key=uuid.uuid4().hex, ports=ports,
    ).ticket  # fmt: skip
    db.flush()
    touches.take()
    touches.flow.rerun_rules(db, scope, ticket.id, NOW)
    db.flush()
    seen = touches.take()
    assert seen[:2] == ["ticket", "clock"], seen
    assert _in_order(seen), seen
