"""The telling job, the press, the policy page's levels, the nobody line and the
readers of cases, with stand-ins. Not yet run."""

from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import dotmac_inbox.escalation_link as chat
import dotmac_inbox_operations.screens.members as members
import dotmac_network_observability.telling as alarms
import dotmac_operational_escalations.cases as cases
import dotmac_operational_escalations.listing as listing
import dotmac_operational_escalations.service as service
import dotmac_operational_escalations.telling as telling
import dotmac_operational_escalations.web as page
import dotmac_support_flows.standard as tickets
import pytest
from dotmac_inbox_operations.contracts import MemberKind
from dotmac_kernel import hold_road
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_operational_escalations.cases import Case
from dotmac_operational_escalations.contracts import EscalationStatus

NOW = datetime(2026, 1, 7, 12, tzinfo=UTC)


def _row(**said):
    base = dict(
        id=uuid4(),
        subject_type="ticket",
        subject_reference="made-up",
        status=EscalationStatus.OPEN,
        raised_at=NOW - timedelta(hours=5),
        told_level=0,
        told_round=0,
        told_at=None,
        nobody=False,
        fault=None,
    )
    return SimpleNamespace(**{**base, **said})


@pytest.fixture
def job(monkeypatch):
    sent: list[dict] = []
    version = SimpleNamespace(
        levels=[
            {"after_hours": 1, "roles": ["admin"], "people": []},
            {"after_hours": 4, "roles": ["admin"], "people": []},
        ],
        repeat_hours=2,
        after_taken=None,
        clock=None,
    )
    hours = SimpleNamespace(hours_between=lambda a, b: (b - a).total_seconds() / 3600)
    monkeypatch.setattr(telling, "calendar_for", lambda *a: hours)
    monkeypatch.setattr(telling, "case_of", lambda *a: Case(number="T-1"))
    monkeypatch.setattr(telling, "_held", lambda *a: "")
    made = [1]

    def raised(db, tenant, notice, **said):
        sent.append(said)
        return made[0]

    monkeypatch.setattr(telling, "raise_notice", raised)

    policy = SimpleNamespace(
        id=uuid4(),
        name="Made up",
        on_since=NOW - timedelta(days=30),
        summary_at=None,
    )

    def run(*rows):
        db = SimpleNamespace(
            execute=lambda q: SimpleNamespace(
                all=lambda: [(row, version, policy) for row in rows]
            ),
            begin_nested=nullcontext,
            flush=lambda: None,
        )
        return telling.tell(db, tenant_id=uuid4(), now=NOW)

    monkeypatch.setattr(telling, "holders", lambda *a: ())
    run.policy = policy
    return run, sent, made


def test_each_level_reached_is_told_and_the_highest_repeats(job) -> None:
    run, sent, _ = job
    row = _row()
    run(row)
    assert [s["key"].split(":")[2] for s in sent] == ["1", "2"]
    assert row.told_level == 2 and not row.nobody
    sent.clear()
    run(row)
    assert not sent  # not before the repeat is due
    row.told_at = NOW - timedelta(hours=2)
    run(row)
    assert [s["key"].split(":")[2] for s in sent] == ["2"]


def test_taking_ends_repeats_and_not_the_clock(job) -> None:
    run, sent, _ = job
    taken = _row(
        status=EscalationStatus.ACKNOWLEDGED,
        told_level=2,
        told_at=NOW - timedelta(hours=9),
    )
    run(taken)
    assert not sent
    early = _row(
        status=EscalationStatus.ACKNOWLEDGED,
        told_level=1,
        told_at=NOW - timedelta(hours=9),
    )
    run(early)
    assert [s["key"].split(":")[2] for s in sent] == ["2"]


def test_nobody_found_is_kept_on_the_escalation(job) -> None:
    run, _, made = job
    made[0] = 0
    row = _row()
    run(row)
    assert row.nobody


def test_the_press_takes_every_open_one(monkeypatch) -> None:
    taken = []
    monkeypatch.setattr(
        telling,
        "acknowledge_escalation",
        lambda db, **said: taken.append(said["command"].actor_reference),
    )
    db = SimpleNamespace(scalars=lambda q: SimpleNamespace(all=lambda: [uuid4()]))
    actor = uuid4()
    assert hold_road.take(db, uuid4(), "ticket", "made-up", actor, NOW) == 1
    assert taken == [str(actor)]


def test_the_page_refuses_an_unknown_role_and_skips_a_blank_row(monkeypatch) -> None:
    monkeypatch.setattr(
        page, "role_choices", stand_in(page.role_choices, lambda *a: ["admin"])
    )
    assert page._levels_asked(None, uuid4(), ["x"], ["admin"], [""]) is None
    assert page._levels_asked(None, uuid4(), ["1"], ["other"], [""]) is None
    found = page._levels_asked(None, uuid4(), ["1", ""], ["admin", ""], ["", ""])
    assert [level.after_hours for level in found] == [1]
    assert page._levels_shown(None, None) == [{"after": "", "roles": "", "people": ""}]


def test_the_nobody_line_is_for_who_manages_policies() -> None:
    def ctx(can: bool, count: int):
        return SimpleNamespace(
            tenant_id=uuid4(),
            can=lambda right: can,
            db=SimpleNamespace(scalar=lambda q: count),
        )

    assert listing.waits(ctx(False, 3)) is None
    assert listing.waits(ctx(True, 0)) is None
    assert listing.waits(ctx(True, 3)).filters == {"nobody": "yes"}


def test_a_ticket_is_read_with_its_holder_and_team() -> None:
    tenant, person, team = uuid4(), uuid4(), uuid4()
    ticket = SimpleNamespace(
        tenant_id=tenant,
        number="T-1",
        status="open",
        assigned_to_id=person,
        assigned_team_id=team,
    )
    db = SimpleNamespace(get=lambda *a: ticket)
    case = tickets._ticket_case(db, tenant, str(uuid4()))
    assert case.people == (person,) and case.number == "T-1"
    assert case.leaders == (("workforce.team_lead", team),)
    assert tickets._ticket_case(db, uuid4(), str(uuid4())) is None


def test_a_chat_is_named_by_channel_and_start(monkeypatch) -> None:
    tenant = uuid4()
    row = SimpleNamespace(
        id=uuid4(),
        tenant_id=tenant,
        channel="web_chat",
        first_message_at=NOW,
        status="open",
    )
    monkeypatch.setattr(chat, "company_zone", lambda *a: UTC)
    monkeypatch.setattr(
        chat.facts, "who_of", stand_in(chat.facts.who_of, lambda *a: (None, (), ()))
    )
    case = chat._case(SimpleNamespace(get=lambda *a: row), tenant, str(row.id))
    assert case.number == "web chat of 07 Jan 12:00"


def test_a_finished_ticket_is_not_open() -> None:
    tenant = uuid4()
    for status, open_ in (
        ("open", True),
        ("on_hold", True),
        ("resolved", False),
        ("closed", False),
        ("cancelled", False),
        ("merged", False),
    ):
        ticket = SimpleNamespace(
            tenant_id=tenant,
            number="T-1",
            status=status,
            assigned_to_id=None,
            assigned_team_id=None,
        )
        db = SimpleNamespace(get=lambda *a, t=ticket: t)
        assert tickets._ticket_case(db, tenant, str(uuid4())).open is open_, status


def test_a_resolved_conversation_is_not_open(monkeypatch) -> None:
    tenant = uuid4()
    monkeypatch.setattr(chat, "company_zone", lambda *a: UTC)
    monkeypatch.setattr(
        chat.facts, "who_of", stand_in(chat.facts.who_of, lambda *a: (None, (), ()))
    )
    for status, open_ in (("open", True), ("pending", True), ("resolved", False)):
        row = SimpleNamespace(
            id=uuid4(),
            tenant_id=tenant,
            channel="email",
            first_message_at=NOW,
            status=status,
        )
        db = SimpleNamespace(get=lambda *a, r=row: r)
        assert chat._case(db, tenant, str(row.id)).open is open_, status


def test_an_alarm_has_its_rules_role_and_group_as_team(monkeypatch) -> None:
    tenant, team = uuid4(), uuid4()
    alert = SimpleNamespace(
        tenant_id=tenant,
        rule_ref=f"rule:{uuid4()}",
        subject_ref="device-1",
        state="open",
        under_id=None,
    )
    rule = SimpleNamespace(told_role="admin", told_group=f"workforce.team:{team}")
    db = SimpleNamespace(
        get=lambda model, key: alert if model is alarms.Alert else rule
    )
    case = alarms._case(db, tenant, str(uuid4()))
    assert case.team_roles == ("admin",) and case.number == "device-1"
    assert case.leaders == (("workforce.team_lead", team),)


def test_a_queue_names_persons_and_teams_and_no_department(monkeypatch) -> None:
    person, member, team = uuid4(), uuid4(), uuid4()
    keeper = SimpleNamespace(members=lambda db, tenant, t: [member])
    monkeypatch.setattr(members, "_teams", lambda: (keeper,))
    db = SimpleNamespace(
        execute=lambda q: [
            (MemberKind.PERSON, person),
            (MemberKind.TEAM, team),
            (MemberKind.DEPARTMENT, uuid4()),
        ]
    )
    persons, teams = members.named(db, uuid4(), uuid4())
    assert set(persons) == {person, member} and teams == (team,)


def test_an_alarm_stops_at_the_press_unless_its_policy_says(job) -> None:
    run, sent, _ = job
    row = _row(subject_type="alert", status=EscalationStatus.ACKNOWLEDGED, told_level=1)
    run(row)
    assert not sent


def test_a_later_notice_says_who_has_it(monkeypatch) -> None:
    monkeypatch.setattr(telling, "company_zone", lambda *a: UTC)
    db = SimpleNamespace(scalar=lambda q: "Made Up")
    row = _row(
        status=EscalationStatus.ACKNOWLEDGED,
        acknowledged_at=NOW,
        acknowledged_by_reference=str(uuid4()),
    )
    assert telling._held(db, uuid4(), row) == "Made Up has had it since 07 Jan 12:00."
    assert telling._held(db, uuid4(), _row()) == ""


def test_a_department_tells_its_head() -> None:
    head, department = uuid4(), uuid4()
    port = SimpleNamespace(head=lambda db, tenant, one: head)
    assert members.heads(None, uuid4(), {department}, (port,)) == {head}
    assert members.heads(None, uuid4(), {department}, ()) == set()


def test_one_bad_case_does_not_stop_the_others(job, monkeypatch) -> None:
    run, sent, _ = job
    bad, good = _row(subject_reference="bad"), _row()

    def case_of(db, tenant, kind, reference):
        if reference == "bad":
            raise ValueError("made-up fault")
        return Case(number="T-1")

    monkeypatch.setattr(telling, "case_of", case_of)
    counts = run(bad, good)
    assert bad.fault == "ValueError: made-up fault" and good.fault is None
    assert counts["failed"] == 1 and sent


def test_alarms_count_every_hour_and_tickets_working_hours() -> None:
    cases.install_cases("made_up_alarm", lambda *a: None, office_hours=False)
    assert cases.clock_of("made_up_alarm", None) == "always"
    assert cases.clock_of("made_up_alarm", "working") == "working"
    assert cases.clock_of("ticket", None) == "working"


def test_switching_a_policy_off_cancels_its_open_cases(monkeypatch) -> None:
    cancelled = []
    policy = SimpleNamespace(active=True, on_since=NOW, summary_at=NOW)
    monkeypatch.setattr(service, "_policy", lambda *a: policy)
    monkeypatch.setattr(
        service,
        "cancel_escalation",
        lambda db, **said: cancelled.append(said["command"].escalation_id),
    )
    ids = [uuid4(), uuid4()]
    db = SimpleNamespace(
        scalars=lambda q: SimpleNamespace(all=lambda: ids), flush=lambda: None
    )
    service.deactivate_policy(db, scope=TenantScope(uuid4()), policy_id=uuid4())
    assert cancelled == ids and policy.on_since is None


def test_the_summary_is_sent_once_and_leaves_out_what_is_closed(
    job, monkeypatch
) -> None:
    run, sent, _ = job
    run.policy.on_since = NOW
    monkeypatch.setattr(
        telling,
        "case_of",
        lambda db, tenant, kind, ref: Case(number=ref, open=ref != "closed"),
    )
    counts = run(
        _row(subject_reference="one"),
        _row(subject_reference="one"),
        _row(subject_reference="closed"),
    )
    assert [s["values"]["count"] for s in sent] == ["1"] and counts["older"] == 1
    assert run.policy.summary_at
    sent.clear()
    assert run(_row())["older"] == 0 and not sent
