"""Who leads whom (`dotmac_people.queries`): organisations of named people.

The posts of most of them: director, head under it, lead under head, tech under
lead. Dora is the director, Tom leads the team, Jo is its technician and stands
in as head, which is empty."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterator
from datetime import UTC, date, timedelta
from types import SimpleNamespace

import pytest
from dotmac_approvals import processes
from dotmac_kernel import display
from dotmac_kernel.audit import AuditEvent
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.models import Party, PartyPerson, PartyType, Tenant
from dotmac_kernel.settings_models import DomainSetting
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_people import approval_managers, reporting_line, work, work_team
from dotmac_people.contracts import (
    AssignmentType,
    CreateEmployee,
    CreatePosition,
    EmployeeStatus,
    PositionAssignmentCommand,
    VacancyRoutingPolicy,
)
from dotmac_people.models import (
    TENANT_TABLES,
    Employee,
    Position,
    PositionAssignment,
)
from dotmac_people.queries import leader_to_ask, leaders_of, line_above, team_of
from dotmac_people.service import (
    assign_position,
    create_employee,
    create_position,
    end_assignment,
)
from dotmac_performance import appeals
from dotmac_performance.team import asked_leader
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

TENANT = uuid.uuid4()
OTHER = uuid.uuid4()
START = date(2026, 1, 1)
STANDS_FROM = date(2026, 2, 1)
STANDS_UNTIL = date(2026, 3, 31)
DAY = date(2026, 3, 2)
DAY_AFTER = date(2026, 4, 1)
POSTS = (
    ("director", None),
    ("head", "director"),
    ("lead", "head"),
    ("tech", "lead"),
)


@pytest.fixture
def db(monkeypatch: pytest.MonkeyPatch) -> Iterator[Session]:
    # The event types are installed by an application, not by this test.
    monkeypatch.setattr(
        "dotmac_people.service.enqueue_event", lambda *args, **kwargs: None
    )
    monkeypatch.setattr(
        display, "load_display", lambda db, tenant_id: SimpleNamespace(timezone=UTC)
    )
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_people": None}},
    )
    DomainSetting.__table__.create(engine)  # the company's zone
    Tenant.__table__.create(engine)
    Party.__table__.create(engine)
    PartyPerson.__table__.create(engine)
    AuditEvent.__table__.create(engine)
    from dotmac_people import models

    for table_name in TENANT_TABLES:
        models.metadata_table(table_name).create(engine)
    with Session(engine) as session:
        session.add(Tenant(id=TENANT, slug="alpha", name="Alpha"))
        session.add(Tenant(id=OTHER, slug="bravo", name="Bravo"))
        session.flush()
        yield session
    engine.dispose()


class Company:
    """Posts and people by name."""

    def __init__(
        self, db: Session, posts: tuple = POSTS, tenant: uuid.UUID = TENANT
    ) -> None:
        self.db = db
        self.tenant = tenant
        self.scope = TenantScope(tenant)
        self.posts: dict[str, Position] = {}
        self.staff: dict[str, Employee] = {}
        for name, parent in posts:
            self.post(name, parent)

    def post(self, name: str, parent: str | None = None) -> Position:
        self.posts[name] = create_position(
            self.db,
            scope=self.scope,
            command=CreatePosition(
                code=name,
                name=name,
                parent_id=None if parent is None else self.posts[parent].id,
            ),
        )
        return self.posts[name]

    def person(self, name: str) -> Employee:
        if name not in self.staff:
            party = uuid.uuid4()
            self.db.add(
                Party(
                    id=party,
                    tenant_id=self.tenant,
                    party_type=PartyType.person,
                    display_name=name,
                )
            )
            self.db.add(PartyPerson(party_id=party, first_name=name, last_name="X"))
            self.db.flush()
            self.staff[name] = create_employee(
                self.db,
                scope=self.scope,
                command=CreateEmployee(
                    party_id=party,
                    employee_code=name,
                    date_of_joining=START,
                ),
            )
        return self.staff[name]

    def holds(
        self,
        name: str,
        post: str,
        kind: AssignmentType = AssignmentType.PRIMARY,
        start: date = START,
        end: date | None = None,
    ) -> None:
        assign_position(
            self.db,
            scope=self.scope,
            command=PositionAssignmentCommand(
                employee_id=self.person(name).id,
                position_id=self.posts[post].id,
                assignment_type=kind,
                start_date=start,
                end_date=end,
            ),
        )

    def moves(self, name: str, post: str, last_day: date) -> None:
        """Ends their holding of ``post``; from the next day they hold another."""
        held = self.db.scalars(
            select(PositionAssignment).where(
                PositionAssignment.employee_id == self.staff[name].id,
                PositionAssignment.position_id == self.posts[post].id,
            )
        ).one()
        end_assignment(
            self.db, scope=self.scope, assignment_id=held.id, end_date=last_day
        )
        self.post("elsewhere", "director")
        self.holds(name, "elsewhere", start=last_day + timedelta(days=1))

    def stands_in(self, name: str, post: str) -> None:
        self.holds(name, post, AssignmentType.ACTING, STANDS_FROM, STANDS_UNTIL)

    def _named(self, employee_ids: list) -> list[str]:
        names = {row.id: name for name, row in self.staff.items()}
        return [names[one] for one in employee_ids]

    def team(self, name: str, day: date = DAY) -> set[str]:
        asked = team_of(self.staff[name].party_id, day)
        return set(self._named(list(self.db.scalars(asked))))

    def line(self, name: str, day: date = DAY) -> list[str]:
        found = line_above(self.db, self.tenant, self.staff[name].id, day)
        return self._named([one.employee_id for one in found])

    def asked(self, name: str, day: date = DAY) -> str | None:
        found = leader_to_ask(self.db, self.tenant, self.staff[name].id, day)
        return None if found is None else self._named([found.employee_id])[0]

    def leaders(self, name: str, day: date = DAY) -> set[str]:
        found = leaders_of(self.db, self.tenant, self.staff[name].id, day)
        return set(self._named([one.employee_id for one in found]))


def three(db: Session, posts: tuple = POSTS, director: bool = True) -> Company:
    company = Company(db, posts)
    if director:
        company.holds("dora", "director")
    company.holds("tom", "lead")
    company.holds("jo", "tech")
    company.stands_in("jo", "head")
    return company


def test_who_stands_in_from_below_stays_in_the_line_of_their_usual_leader(
    db: Session,
) -> None:
    company = three(db)
    assert company.line("tom") == ["jo", "dora"]
    assert company.asked("tom") == "jo"
    assert company.leaders("tom") == {"jo"}
    assert company.team("jo") == {"tom"}
    assert company.team("tom") == set()


def test_who_stands_in_from_below_is_led_from_above_that_post_only(
    db: Session,
) -> None:
    company = three(db)
    assert company.line("jo") == ["dora"]
    assert company.asked("jo") == "dora"
    assert company.leaders("jo") == {"dora"}
    assert company.team("dora") == {"jo"}
    # The day after, the usual leader again.
    assert company.line("jo", DAY_AFTER) == ["tom", "dora"]
    assert company.leaders("jo", DAY_AFTER) == {"tom"}
    assert company.team("tom", DAY_AFTER) == {"jo"}
    assert company.team("jo", DAY_AFTER) == set()


def test_the_main_holder_of_the_post_stood_in_for_leads_the_stand_in_too(
    db: Session,
) -> None:
    company = three(db)
    company.holds("hana", "head")
    assert company.line("jo") == ["hana", "dora"]
    assert company.leaders("jo") == {"hana", "dora"}
    assert company.team("hana") == {"tom", "jo"}
    assert company.team("dora") == {"hana", "jo"}
    assert company.asked("tom") == "hana"
    assert "hana" not in company.team("jo")


def test_two_who_both_stand_in_from_below_dont_lead_each_other(
    db: Session,
) -> None:
    company = three(db)
    company.post("tech2", "lead")
    company.holds("kim", "tech2")
    company.stands_in("kim", "head")
    assert "kim" not in company.team("jo")
    assert "jo" not in company.team("kim")
    assert company.leaders("jo") == {"dora"}
    assert company.leaders("kim") == {"dora"}
    assert company.team("dora") == {"jo", "kim"}


def test_who_stands_in_below_their_own_post_is_led_by_nobody_there(
    db: Session,
) -> None:
    company = three(db)
    company.stands_in("dora", "lead")
    assert company.leaders("dora") == set()
    assert company.line("dora") == []
    assert "dora" not in company.team("jo")
    assert "dora" not in company.team("tom")


def test_a_suspended_stand_in_holds_nothing(db: Session) -> None:
    company = three(db)
    company.person("jo").status = EmployeeStatus.SUSPENDED
    db.flush()
    assert company.team("jo") == set()
    assert company.team("tom") == {"jo"}
    assert company.line("jo") == ["tom", "dora"]
    assert company.line("tom") == ["dora"]
    # still written at both posts, so led at both
    assert company.leaders("jo") == {"tom", "dora"}


def test_an_empty_post_that_blocks_below_ones_own_post_is_not_met(
    db: Session,
) -> None:
    company = Company(db)
    company.posts["lead"].vacancy_routing_policy = VacancyRoutingPolicy.BLOCK
    db.flush()
    company.holds("dora", "director")
    company.holds("jo", "tech")
    company.stands_in("jo", "head")
    assert company.asked("jo") == "dora"
    assert "jo" in company.team("dora")


def test_an_empty_post_that_blocks_above_the_post_stood_in_for_ends_the_line(
    db: Session,
) -> None:
    company = three(db, director=False)
    company.posts["director"].vacancy_routing_policy = VacancyRoutingPolicy.BLOCK
    db.flush()
    assert company.line("jo") == []
    assert company.leaders("jo") == set()


# ── the two directions agree ────────────────────────────────────────────────

DAYS = (date(2026, 1, 15), DAY, DAY_AFTER)
ACTING = AssignmentType.ACTING


def every_shape(db: Session) -> Company:
    """One organisation with all of them: Jo stands in from below; Sam is the
    second holder of the lead post; Tom leads a second post; suspended, on
    leave and left people hold posts with somebody under them; an empty post
    that blocks, one that tells HR, one out of use; and Dora stands in two
    steps below a manager."""
    company = three(db)
    company.holds("sam", "lead", ACTING)
    company.post("tech2", "lead")
    company.holds("uma", "tech2")
    company.post("sec", "director")
    company.holds("tom", "sec", ACTING)
    company.post("secstaff", "sec")
    company.holds("pia", "secstaff")
    for name, holder, below in (
        ("suspended_post", "sue", "uli"),
        ("leave_post", "lee", "ann"),
        ("left_post", "gil", "bo"),
        ("blocking", None, "cal"),
        ("telling", None, "nia"),
        ("unused", "ned", "ola"),
        ("manager", "mo", None),
    ):
        company.post(name, "director")
        if holder is not None:
            company.holds(holder, name)
        if below is not None:
            company.post(f"under_{name}", name)
            company.holds(below, f"under_{name}")
    company.post("teamlead", "manager")
    company.holds("dora", "teamlead", ACTING)
    company.post("worker", "teamlead")
    company.holds("wes", "worker")
    company.person("sue").status = EmployeeStatus.SUSPENDED
    company.person("lee").status = EmployeeStatus.ON_LEAVE
    company.person("gil").status = EmployeeStatus.RESIGNED
    company.person("gil").date_of_leaving = date(2026, 2, 15)
    company.posts["blocking"].vacancy_routing_policy = VacancyRoutingPolicy.BLOCK
    company.posts[
        "telling"
    ].vacancy_routing_policy = VacancyRoutingPolicy.NOTIFY_HR_THEN_SKIP
    company.posts["unused"].is_active = False
    db.flush()
    return company


def with_a_main_holder(db: Session) -> Company:
    company = three(db)
    company.holds("hana", "head")
    return company


def two_stand_ins(db: Session) -> Company:
    company = three(db)
    company.post("tech2", "lead")
    company.holds("kim", "tech2")
    company.stands_in("kim", "head")
    return company


def director_below(db: Session) -> Company:
    company = three(db)
    company.stands_in("dora", "lead")
    return company


@pytest.mark.parametrize(
    "build",
    [every_shape, three, with_a_main_holder, two_stand_ins, director_below],
)
def test_a_leads_b_and_b_is_in_as_team_agree_on_every_day(
    db: Session, build: Callable[[Session], Company]
) -> None:
    company = build(db)
    for day in DAYS:
        teams = {name: company.team(name, day) for name in company.staff}
        leaders = {name: company.leaders(name, day) for name in company.staff}
        for b in company.staff:
            for a in company.staff:
                assert (a in leaders[b]) == (b in teams[a]), (day, a, b)
                # one branch each: never both ways
                assert not (a in leaders[b] and b in leaders[a]), (day, a, b)
            asked = company.asked(b, day)
            last = company.staff[b].date_of_leaving
            if last is not None and last < day:
                # who has left is in no team; who is asked led them to the end
                assert not leaders[b], (day, b)
                assert asked is None or asked in company.leaders(b, last), (day, b)
            else:
                assert asked is None or asked in leaders[b], (day, b, asked)
            assert not teams[b] & set(company.line(b, day)), (day, b)


# ── one by one ──────────────────────────────────────────────────────────────


def chain(db: Session) -> Company:
    """Dora, under her Mia, under her Lin."""
    company = Company(db, (("top", None), ("mid", "top"), ("low", "mid")))
    company.holds("dora", "top")
    company.holds("mia", "mid")
    company.holds("lin", "low")
    return company


def in_my_team(company: Company, name: str) -> set[str]:
    """The answer behind "My team", its hours and its figures."""
    ctx = SimpleNamespace(
        db=company.db,
        tenant_id=company.tenant,
        actor_id=str(company.staff[name].party_id),
    )
    parties = {row.party_id: who for who, row in company.staff.items()}
    return {parties[one] for one in work_team._reports(ctx)}


def test_with_a_main_and_an_acting_post_one_person_is_named_everywhere(
    db: Session,
) -> None:
    company = Company(db, (("a", None), ("a1", "a"), ("b", None), ("b1", "b")))
    company.holds("al", "a")
    company.holds("bea", "b")
    company.holds("max", "a1")
    company.holds("max", "b1", ACTING, STANDS_FROM)
    mine = company.staff["max"]
    al = company.staff["al"]
    # the reviewer of a round and the leader of a plan
    assert asked_leader(db, TENANT, mine.id) == al.id
    # "Reports to"
    assert reporting_line._manager(db, TENANT, mine.id) == al.id
    # leave, claims and the rest
    assert work.manager_to_ask(db, TENANT, mine.party_id) == al.party_id


def test_a_second_post_and_a_second_holder_show_their_people_in_my_team(
    db: Session,
) -> None:
    company = Company(
        db,
        (
            ("top", None),
            ("a", "top"),
            ("a1", "a"),
            ("b", "top"),
            ("b1", "b"),
            ("c", "top"),
            ("c1", "c"),
        ),
    )
    company.holds("lou", "a")
    company.holds("kay", "a", ACTING)
    company.holds("lou", "b", ACTING)
    company.holds("cyn", "c")
    for name, post in (("amy", "a1"), ("ben", "b1"), ("cal", "c1")):
        company.holds(name, post)
    assert in_my_team(company, "lou") == {"amy", "ben"}
    assert in_my_team(company, "kay") == {"amy"}


def decided(company: Company, name: str) -> set[str]:
    """Who is shut out of an appeal of this person's appraisal by the line."""
    appraisal = SimpleNamespace(
        id=uuid.uuid4(),
        tenant_id=company.tenant,
        employee_id=company.staff[name].id,
        reviewer_id=None,
    )
    found = appeals._decided(company.db, company.tenant, appraisal)
    return set(company._named(list(found)))


def test_no_leader_of_who_appealed_handles_the_appeal(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(appeals, "names_of", lambda *a: ())
    monkeypatch.setattr(appeals, "company_day", lambda db, tenant_id, now: DAY)
    company = three(db)
    company.holds("sam", "lead", ACTING)
    company.post("tech2", "lead")
    company.holds("uma", "tech2")
    # who holds the post above their own: the next leader up
    assert decided(company, "jo") == {"dora"}
    # two holders above
    assert decided(company, "uma") == {"tom", "sam"}
    # and for somebody who has left since (D-1672)
    company.person("uma").status = EmployeeStatus.RESIGNED
    company.person("uma").date_of_leaving = date(2026, 2, 15)
    db.flush()
    assert decided(company, "uma") == {"tom", "sam"}
    # and when one of those leaders has moved to another post since
    company.moves("tom", "lead", date(2026, 2, 20))
    assert decided(company, "uma") == {"tom", "sam"}


def test_somebody_suspended_leads_nobody_and_the_next_one_does(
    db: Session,
) -> None:
    company = chain(db)
    company.person("mia").status = EmployeeStatus.SUSPENDED
    db.flush()
    assert company.team("mia") == set()
    assert company.team("dora") == {"mia", "lin"}
    assert in_my_team(company, "dora") == {"mia", "lin"}


def test_somebody_on_leave_still_leads(db: Session) -> None:
    company = chain(db)
    company.person("mia").status = EmployeeStatus.ON_LEAVE
    db.flush()
    assert company.team("mia") == {"lin"}
    assert company.team("dora") == {"mia"}


def test_the_day_after_the_last_day_nobody_is_in_their_team(db: Session) -> None:
    company = chain(db)
    company.person("mia").status = EmployeeStatus.RESIGNED
    company.person("mia").date_of_leaving = DAY
    db.flush()
    assert company.team("mia") == {"lin"}
    assert company.team("mia", DAY + timedelta(days=1)) == set()
    assert company.team("dora", DAY + timedelta(days=1)) == {"lin"}


def test_the_director_standing_in_below_a_manager_is_not_in_their_team(
    db: Session,
) -> None:
    company = Company(
        db,
        (
            ("director", None),
            ("manager", "director"),
            ("teamlead", "manager"),
            ("worker", "teamlead"),
        ),
    )
    company.holds("dora", "director")
    company.holds("mo", "manager")
    company.holds("wes", "worker")
    company.holds("dora", "teamlead", ACTING)
    assert "dora" not in company.team("mo")
    assert company.leaders("dora") == set()
    assert "mo" in company.team("dora")
    assert company.leaders("mo") == {"dora"}


def test_a_post_above_that_only_you_hold_is_passed_also_when_it_blocks(
    db: Session,
) -> None:
    company = chain(db)
    company.posts["mid"].vacancy_routing_policy = VacancyRoutingPolicy.BLOCK
    db.flush()
    company.holds("lin", "mid", ACTING)
    # Mia holds it too: take her out of it
    company.person("mia").status = EmployeeStatus.SUSPENDED
    db.flush()
    assert company.asked("lin") == "dora"
    assert "lin" in company.team("dora")


def test_who_holds_a_post_out_of_use_is_still_led(db: Session) -> None:
    company = chain(db)
    company.posts["mid"].is_active = False
    db.flush()
    assert company.team("mia") == {"lin"}
    assert company.team("dora") == {"mia"}


def test_an_empty_post_that_blocks_still_stops_the_line(db: Session) -> None:
    company = chain(db)
    company.posts["mid"].vacancy_routing_policy = VacancyRoutingPolicy.BLOCK
    company.person("mia").status = EmployeeStatus.SUSPENDED
    db.flush()
    assert company.line("lin") == []
    assert "lin" not in company.team("dora")


def test_a_claim_over_the_junior_stand_ins_limit_goes_to_the_next_post_up(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    company = three(db)
    monkeypatch.setattr(approval_managers, "day_of", lambda db, tenant_id: DAY)
    party = {name: row.party_id for name, row in company.staff.items()}
    monkeypatch.setattr(
        processes,
        "authority_refusal",
        stand_in(
            processes.authority_refusal,
            lambda db, **kw: "over" if kw["person_id"] == party["jo"] else None,
        ),
    )
    people = SimpleNamespace(
        line_above=lambda one: approval_managers._line_above(db, TENANT, one),
        holds=lambda one, permission: True,
    )
    found = processes._manager_with_authority(
        db,
        TENANT,
        SimpleNamespace(act_permission="claims.decide"),
        {},
        party["tom"],
        frozenset(),
        people,
    )
    assert found == party["dora"]


def test_who_holds_the_post_above_their_own_is_asked_of_the_next_leader(
    db: Session,
) -> None:
    company = chain(db)
    company.holds("lin", "mid", ACTING)
    company.person("mia").status = EmployeeStatus.SUSPENDED
    db.flush()
    lin = company.staff["lin"]
    assert work.manager_to_ask(db, TENANT, lin.party_id) == (
        company.staff["dora"].party_id
    )


def test_another_companys_posts_give_nothing(db: Session) -> None:
    ours = chain(db)
    theirs = Company(db, (("x", None), ("y", "x")), tenant=OTHER)
    theirs.holds("olu", "x")
    theirs.holds("pat", "y")
    assert ours.team("dora") == {"mia"}
    assert theirs.team("olu") == {"pat"}
    assert line_above(db, OTHER, ours.staff["lin"].id, DAY) == ()
