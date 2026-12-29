"""Whom a person leads, and who has left for good (PostgreSQL, real rows)."""

import uuid
from datetime import UTC, date, datetime

from dotmac_kernel.datasets import STAFF
from dotmac_kernel.lists import ListContext
from dotmac_people import left, work_team
from dotmac_people.records import EmploymentPeriod, Ending
from dotmac_workforce import work_team as workforce_team
from dotmac_workforce.models import TeamMembership, WorkforceTeam
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from tests.test_people_isolation import _seed_plane, migrated_people  # noqa: F401
from tests.test_workforce_isolation import migrated  # noqa: F401


def _ctx(db: Session, tenant: uuid.UUID, person: uuid.UUID) -> ListContext:
    return ListContext(
        db=db,
        tenant_id=tenant,
        actor=None,
        actor_id=str(person),
        now=datetime.now(UTC),
        permissions=frozenset(),
        audience=STAFF,
    )


def test_a_lead_leads_the_members_of_their_teams_only(migrated) -> None:  # noqa: F811
    tenant = uuid.uuid4()
    lead, member, gone, other = (uuid.uuid4() for _ in range(4))
    engine = create_engine(migrated[0])
    with Session(engine) as db:
        db.execute(
            text("INSERT INTO public.tenants (id, slug, name) VALUES (:t, 'w', 'w')"),
            {"t": tenant},
        )
        led, not_led = (
            WorkforceTeam(
                tenant_id=tenant, code=code, name=code, lead_reference=str(who)
            )
            for code, who in (("led", lead), ("other", other))
        )
        db.add_all([led, not_led])
        db.flush()
        for team, who, active in (
            (led, member, True),
            (led, gone, False),  # no longer in it
            (not_led, lead, True),  # a member there, not its lead
            (not_led, other, True),
        ):
            db.add(
                TeamMembership(
                    tenant_id=tenant,
                    team_id=team.id,
                    worker_reference=str(who),
                    active=active,
                )
            )
        db.flush()
        ctx = _ctx(db, tenant, lead)
        assert workforce_team._led(ctx) == [member]
        assert workforce_team._led_teams(ctx) == [led.id]
        assert other in workforce_team._people(ctx)  # in a team, not led
    engine.dispose()


def test_only_a_closed_leaving_is_final(migrated_people) -> None:  # noqa: F811
    tenant, _ = _seed_plane(migrated_people[0])
    engine = create_engine(migrated_people[0])
    with Session(engine) as db:
        employee, party = db.execute(
            text("SELECT id, party_id FROM mod_people.employees WHERE tenant_id = :t"),
            {"t": tenant},
        ).one()
        ctx = _ctx(db, tenant, party)
        assert work_team._reports(ctx) == []
        db.execute(
            text(
                "UPDATE mod_people.employees SET status = 'RESIGNED', "
                "date_of_leaving = DATE '2026-03-01' WHERE id = :id"
            ),
            {"id": employee},
        )
        period = EmploymentPeriod(
            tenant_id=tenant,
            employee_id=employee,
            started_on=date(2026, 1, 1),
            ended_on=date(2026, 3, 1),
            how=Ending.RESIGNED,
            reason="moved",
            ordered_by=party,
        )
        db.add(period)
        db.flush()
        assert left.left_for_good(db, tenant, [party]) == set()  # not closed yet
        period.closed_at = datetime.now(UTC)
        db.flush()
        assert left.left_for_good(db, tenant, [party]) == {party}
        db.execute(
            text("UPDATE mod_people.employees SET status = 'ACTIVE' WHERE id = :id"),
            {"id": employee},
        )
        assert left.left_for_good(db, tenant, [party]) == set()  # taken on again
    engine.dispose()
