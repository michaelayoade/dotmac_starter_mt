"""What each source of "what waits for me" gives, and "Later" on the list.

The record-visibility rule has its own tests; here it is stood in for, so that
each source's own conditions are what is under test."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from dotmac_compliance_reporting import work as duties
from dotmac_compliance_reporting.models import (
    TENANT_MODELS,
    DutyPeriod,
    ReportingObligation,
)
from dotmac_kernel.lists import STAFF, FieldErrors, ListContext
from dotmac_kernel.models import Tenant
from dotmac_kernel.waiting import FREE, MINE, TEAM, MyTeam, WorkItem
from dotmac_people import work_team as reports
from dotmac_staff_workspace import work_list
from dotmac_workflow_runtime import work as runs
from dotmac_workflow_runtime.automation_models import AutomationRule, AutomationRun
from dotmac_workforce import models as workforce
from dotmac_workforce import work_team as teams
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

TENANT, ME, OTHER = uuid4(), uuid4(), uuid4()
NOW = datetime(2026, 4, 2, 9, 0, tzinfo=UTC)


def _ctx(db, actor: UUID = ME, tenant: UUID = TENANT) -> ListContext:
    return ListContext(
        db=db,
        tenant_id=tenant,
        actor=SimpleNamespace(id=actor),
        actor_id=str(actor),
        now=NOW,
        permissions=frozenset({work_list.READ}),
        audience=STAFF,
    )


def _database(schema: str, tables) -> Iterator[Session]:
    engine = create_engine(
        "sqlite:///:memory:", execution_options={"schema_translate_map": {schema: None}}
    )
    for table in (Tenant.__table__, *tables):
        table.create(engine)
    with Session(engine) as session:
        session.add(Tenant(id=TENANT, slug="alpha", name="Alpha"))
        session.flush()
        yield session
    engine.dispose()


@pytest.fixture
def compliance() -> Iterator[Session]:
    yield from _database("mod_compliance", [m.__table__ for m in TENANT_MODELS])


def _period(db: Session, code: str) -> DutyPeriod:
    duty = ReportingObligation(
        tenant_id=TENANT, code=code, jurisdiction="Office", title=f"Return {code}"
    )
    db.add(duty)
    db.flush()
    period = DutyPeriod(
        tenant_id=TENANT,
        obligation_id=duty.id,
        period_start=date(2026, 3, 1),
        period_end=date(2026, 3, 31),
        due_on=date(2026, 4, 21),
        status="open",
    )
    db.add(period)
    db.flush()
    return period


def test_a_duty_is_its_holders_and_an_unheld_one_is_the_keepers(
    compliance: Session, monkeypatch
) -> None:
    mine, theirs, nobodys, unseen = (
        _period(compliance, code) for code in ("A", "B", "C", "D")
    )
    held = {"Return A": {ME}, "Return B": {OTHER}, "Return D": {ME}}
    monkeypatch.setattr(
        duties.holders, "holders", lambda db, tenant, duty: held.get(duty.title, set())
    )
    seen = select(DutyPeriod.id).where(DutyPeriod.id != unseen.id)
    monkeypatch.setattr(duties, "work_seen", lambda ctx, model, holds: [seen])

    def rows(view, keeper=True):
        found = duties._rows(
            _ctx(compliance),
            view,
            lambda right: keeper,
            MyTeam(people=frozenset({OTHER})),
        )
        return [item.record_id for item in found]

    assert rows(MINE) == [str(mine.id)]
    assert rows(TEAM) == [str(theirs.id)]
    assert rows(FREE) == [str(nobodys.id)]
    assert rows(FREE, keeper=False) == []
    monkeypatch.setattr(duties, "work_seen", lambda ctx, model, holds: None)
    assert rows(MINE) == []


@pytest.fixture
def workflow() -> Iterator[Session]:
    yield from _database(
        "mod_workflow", [AutomationRule.__table__, AutomationRun.__table__]
    )


def _rule(db: Session, name: str, maker: UUID, *statuses: str) -> list[AutomationRun]:
    rule = AutomationRule(
        tenant_id=TENANT,
        name=name,
        record_kind="x",
        event="made",
        effect="action:x",
        maker_id=maker,
    )
    db.add(rule)
    db.flush()
    made = []
    for hour, status in enumerate(statuses):
        run = AutomationRun(
            tenant_id=TENANT,
            rule_id=rule.id,
            rule_version=1,
            record_id=uuid4(),
            event_ref="e",
            dedupe=f"{hour}",
            status=status,
            made_at=NOW + timedelta(hours=hour),
        )
        db.add(run)
        made.append(run)
    db.flush()
    return made


def test_a_failed_run_waits_for_the_rules_maker_until_one_succeeds(
    workflow: Session,
) -> None:
    waiting = _rule(workflow, "still failing", ME, "done", "failed")
    mended = _rule(workflow, "since mended", ME, "failed", "done")
    mended[1].record_id = mended[0].record_id
    elsewhere = _rule(workflow, "done for another record", ME, "failed", "done")
    workflow.flush()
    _rule(workflow, "another's", OTHER, "failed")

    def rows(view=MINE, may=True):
        return runs._rows(_ctx(workflow), view, lambda right: may, MyTeam())

    assert {(i.record_id, i.title) for i in rows()} == {
        (str(waiting[1].id), "still failing"),
        (str(elsewhere[0].id), "done for another record"),
    }
    assert rows(may=False) == []
    assert rows(view=TEAM) == []


@pytest.fixture
def worked() -> Iterator[Session]:
    yield from _database(
        "mod_workforce",
        [workforce.WorkforceTeam.__table__, workforce.TeamMembership.__table__],
    )


def test_workforce_says_my_teams_and_who_else_is_in_them(
    worked: Session, monkeypatch
) -> None:
    monkeypatch.setattr(teams, "employment_road", lambda: None)
    mine, other = (
        workforce.WorkforceTeam(tenant_id=TENANT, code=code, name=code)
        for code in ("mine", "other")
    )
    worked.add_all([mine, other])
    worked.flush()
    stranger = uuid4()
    for team, who, active in (
        (mine, str(ME), True),
        (mine, str(OTHER), True),
        (mine, "somebody without a sign-in", True),
        (mine, str(uuid4()), False),
        (other, str(stranger), True),
    ):
        worked.add(
            workforce.TeamMembership(
                tenant_id=TENANT,
                team_id=team.id,
                worker_reference=who,
                active=active,
                joined_at=NOW,
            )
        )
    worked.flush()
    assert teams._teams(_ctx(worked)) == [mine.id]
    assert set(teams._people(_ctx(worked))) == {ME, OTHER}
    assert teams._people(_ctx(worked, actor=uuid4())) == []


def test_somebody_past_their_last_day_is_in_no_team(monkeypatch) -> None:
    stays, goes = uuid4(), uuid4()
    road = SimpleNamespace(left=lambda db, tenant, day: "left")
    monkeypatch.setattr(teams, "employment_road", lambda: road)
    ctx = SimpleNamespace(db=SimpleNamespace(scalars=lambda q: [goes]), tenant_id=ME)
    assert teams._still_here(ctx, [stays, goes]) == [stays]


def test_somebody_without_an_employment_has_no_reports(monkeypatch) -> None:
    monkeypatch.setattr(reports, "employee_for_person", lambda db, **_: None)
    assert reports._reports(_ctx(None)) == []


def test_later_hides_an_item_for_this_person_until_the_day(
    db, tenant_row, monkeypatch
) -> None:
    item = WorkItem(
        source="s", record_id="1", title="A thing", kind="Thing", held=MINE, href="/x"
    )
    monkeypatch.setattr(
        work_list, "work_items", lambda ctx, view: [item] if view == MINE else []
    )
    me = _ctx(db, tenant=tenant_row.id)
    other = _ctx(db, actor=OTHER, tenant=tenant_row.id)

    def ids(ctx, view=MINE):
        return [row["id"] for row in work_list._all(ctx, view)]

    with pytest.raises(FieldErrors):
        work_list._later(me, "s:1", {"until": "2026-04-02"}, None)  # today
    assert ids(me) == ["s:1"]
    work_list._later(me, "s:1", {"until": "2026-04-10"}, None)
    assert ids(me) == [] and ids(me, work_list.ASIDE) == ["s:1"]
    assert ids(other) == ["s:1"]
    after = ListContext(
        db=db,
        tenant_id=tenant_row.id,
        actor=me.actor,
        actor_id=me.actor_id,
        now=datetime(2026, 4, 11, tzinfo=UTC),
        permissions=me.permissions,
        audience=STAFF,
    )
    assert ids(after) == ["s:1"]
    work_list._bring_back(me, "s:1", {}, None)
    assert ids(me) == ["s:1"]


def test_nothing_is_set_aside_past_the_day_it_is_due(
    db, tenant_row, monkeypatch
) -> None:
    item = WorkItem(
        source="s",
        record_id="1",
        title="A return",
        kind="Duty",
        held=MINE,
        href="/x",
        due=date(2026, 4, 21),
    )
    monkeypatch.setattr(
        work_list, "work_items", lambda ctx, view: [item] if view == MINE else []
    )
    me = _ctx(db, tenant=tenant_row.id)
    with pytest.raises(FieldErrors):
        work_list._later(me, "s:1", {"until": "2026-04-22"}, None)
    work_list._later(me, "s:1", {"until": "2026-04-21"}, None)
