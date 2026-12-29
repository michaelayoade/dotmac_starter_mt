"""What other modules ask of party and customers gives the same rows as the
tables did, with ended and merged ones, and nothing of another company. Written
new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from uuid import UUID

import pytest
import sqlalchemy as sa
from dotmac_customers import accounts_seen, addresses_seen, people_reached
from dotmac_customers.models import (
    CustomerAccount,
    CustomerAddress,
    CustomerContact,
)
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.testing.commands import tenant_session
from dotmac_kernel.testing.kind_conformance import World
from dotmac_party import address_holders, lists, merged_from, ways_seen
from dotmac_party.directory import merge
from dotmac_party.models import (
    CompanyContact,
    Party,
    PartyContactPoint,
    PartyMerge,
)
from dotmac_people import staff_ids_of, staff_seen
from dotmac_people.models import Employee
from dotmac_sales import intake
from sqlalchemy.orm import Session

from tests.causes_customers import _address
from tests.scenarios.people import Cast


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def test_who_was_merged_in(cast: Cast, world: World) -> None:
    kept, one, before = (cast.person(name) for name in ("kept", "one", "before"))
    with tenant_session(cast.engine, cast.organisation) as db:
        for gone, stays in ((before, one), (one, kept)):
            db.add(
                PartyMerge(
                    tenant_id=cast.organisation,
                    kept_party_id=stays,
                    merged_party_id=gone,
                    merged_by=kept,
                    reason="Made-up double",
                )
            )
            db.flush()
    with Session(cast.admin) as db:  # sees every company: only the query limits
        assert merged_from(db, cast.organisation, kept) == (one, before)
        assert merged_from(db, cast.organisation, before) == ()
        assert merged_from(db, world.other_organisation, kept) == ()


def test_the_addresses_are_those_of_the_table(cast: Cast, world: World) -> None:
    with cast.acting("desk", "agent") as ctx:
        used, ended = _address(ctx), _address(ctx)
        ended.in_use = False
        ctx.db.flush()
        ids: set[UUID] = {used.id, ended.id}
    a = CustomerAddress
    columns = [
        column.name for column in addresses_seen(cast.organisation).selected_columns
    ]
    old = sa.select(*(getattr(a, name) for name in columns)).where(
        a.tenant_id == cast.organisation
    )
    with Session(cast.admin) as db:
        rows = db.execute(addresses_seen(cast.organisation)).all()
        assert sorted(rows, key=str) == sorted(db.execute(old).all(), key=str)
        assert {row.id for row in rows} == ids
        assert {row.in_use for row in rows} == {True, False}
        assert not db.execute(addresses_seen(world.other_organisation)).all()


def test_the_accounts_are_those_of_the_table(cast: Cast, world: World) -> None:
    """Closed ones too, and that of a record merged into another, as it stands."""
    kept, gone = cast.person("account holder"), cast.person("merged away")
    with tenant_session(cast.engine, cast.organisation) as db:

        def account(party: UUID, number: str, **more: object) -> UUID:
            row = CustomerAccount(
                tenant_id=cast.organisation,
                party_id=party,
                account_number=number,
                display_name=f"Made-up {number}",
                **more,
            )
            db.add(row)
            db.flush()
            return row.id

        ids = {
            account(kept, "SEEN-1"),
            account(kept, "SEEN-2", status="closed", closed_unused=True),
            account(gone, "SEEN-3"),
        }
        db.add(
            PartyMerge(
                tenant_id=cast.organisation,
                kept_party_id=kept,
                merged_party_id=gone,
                merged_by=kept,
                reason="Made-up double",
            )
        )
    a = CustomerAccount
    old = sa.select(
        a.tenant_id,
        a.id,
        a.account_number,
        a.display_name,
        a.party_id,
        a.status,
        a.customer_since,
        a.created_at,
        a.closed_unused,
    ).where(a.tenant_id == cast.organisation)
    with Session(cast.admin) as db:
        rows = db.execute(accounts_seen(cast.organisation)).all()
        assert sorted(rows, key=str) == sorted(db.execute(old).all(), key=str)
        assert ids <= {row.id for row in rows}
        assert not db.execute(accounts_seen(world.other_organisation)).all()


def test_the_ways_are_those_of_the_table(cast: Cast, world: World) -> None:
    """Ended and claimed ones too; a record merged into another has none
    (D-1598), and nothing of another company."""
    held, gone = cast.person("held"), cast.person("gone")
    shared = "+2348000000101"
    with tenant_session(cast.engine, cast.organisation) as db:

        def way(party: UUID, value: str, **more: object) -> UUID:
            point = PartyContactPoint(
                tenant_id=cast.organisation,
                party_id=party,
                channel_type="phone",
                normalized_value=value,
                **more,
            )
            db.add(point)
            db.flush()
            return point.id

        main = way(held, shared, is_primary=True, display_value="0800 000 0101")
        ended = way(held, "+2348000000102", is_active=False)
        claimed = way(held, "+2348000000103", verification_status="pending")
        left = way(gone, shared)
        db.add(
            PartyMerge(
                tenant_id=cast.organisation,
                kept_party_id=held,
                merged_party_id=gone,
                merged_by=held,
                reason="Made-up double",
            )
        )
    p = PartyContactPoint
    old = sa.select(
        p.id, p.party_id, p.normalized_value, p.is_primary, p.is_active
    ).where(p.tenant_id == cast.organisation, p.party_id != gone)
    with Session(cast.admin) as db:
        rows = db.execute(ways_seen(cast.organisation, ended=True)).all()
        assert sorted(
            (r.id, r.party_id, r.value, r.main, r.active) for r in rows
        ) == sorted(tuple(r) for r in db.execute(old))
        by_id = {r.id: r for r in rows}
        assert {main, ended, claimed} <= set(by_id) and left not in by_id
        assert [by_id[i].claimed for i in (main, claimed)] == [False, True]
        assert by_id[main].shown == "0800 000 0101"
        assert by_id[claimed].shown == "+2348000000103"
        now = {r.id for r in db.execute(ways_seen(cast.organisation))}
        assert main in now and ended not in now
        assert not {
            r.id for r in db.execute(ways_seen(world.other_organisation))
        } & set(by_id)
        asked = address_holders(cast.organisation, shared, proved_only=False)
        assert db.scalars(asked).all() == [held]


def test_an_ended_number_recognises_nobody(cast: Cast) -> None:
    """D-1600: an enquiry isn't given to whoever had this number before."""
    former, now = cast.person("former holder"), cast.person("holder")
    ended, held = "+2348000000201", "+2348000000202"
    with tenant_session(cast.engine, cast.organisation) as db:
        for party, value, active in ((former, ended, False), (now, held, True)):
            db.add(
                PartyContactPoint(
                    tenant_id=cast.organisation,
                    party_id=party,
                    channel_type="phone",
                    normalized_value=value,
                    is_active=active,
                )
            )
        db.flush()
        assert intake._person(db, cast.organisation, [("phone", ended)]) is None
        assert intake._person(db, cast.organisation, [("phone", held)]) == now


def test_after_a_merge_neither_is_a_possible_double(
    cast: Cast, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D-1598: what both had stays on the one merged away and counts for nobody."""
    kept, gone = cast.person("kept double"), cast.person("gone double")
    with tenant_session(cast.engine, cast.organisation) as db:
        for party in (kept, gone):
            db.add(
                PartyContactPoint(
                    tenant_id=cast.organisation,
                    party_id=party,
                    channel_type="phone",
                    normalized_value="+2348000000301",
                )
            )
    # who may see them is not asked here
    monkeypatch.setattr(lists, "_seen_through_records", lambda _viewer: sa.true())
    asked = sa.select(Party.id).where(
        Party.id.in_((kept, gone)),
        lists._doubles_seen(None),  # type: ignore[arg-type]
    )
    with Session(cast.admin) as db:
        assert set(db.scalars(asked)) == {kept, gone}
    with cast.acting("desk", "agent") as ctx:
        merge(
            ctx.db,
            scope=TenantScope(cast.organisation),
            can=lambda _: True,
            actor=ctx.actor.id,
            keep_id=kept,
            drop_id=gone,
            reason="Made-up double",
        )
    with Session(cast.admin) as db:
        assert db.scalars(asked).all() == []


def test_who_is_reached_for_an_account(cast: Cast, world: World) -> None:
    """Its own party, active contacts and a company's active people; a closed
    account too; an ended contact not; nothing of another company."""
    firm, contact, ended, staff, left = (
        cast.person(name) for name in ("firm", "rc", "rx", "cs", "cl")
    )
    with tenant_session(cast.engine, cast.organisation) as db:
        account = CustomerAccount(
            tenant_id=cast.organisation,
            party_id=firm,
            account_number="REACH-1",
            display_name="Made-up Reach",
            status="closed",
        )
        db.add(account)
        db.flush()
        for party, active in ((contact, True), (ended, False)):
            db.add(
                CustomerContact(
                    tenant_id=cast.organisation,
                    account_id=account.id,
                    party_id=party,
                    active=active,
                )
            )
        for party, active in ((staff, True), (left, False)):
            db.add(
                CompanyContact(
                    tenant_id=cast.organisation,
                    company_party_id=firm,
                    person_party_id=party,
                    active=active,
                )
            )
        db.flush()
        account_id = account.id
    with Session(cast.admin) as db:
        rows = db.execute(people_reached(cast.organisation)).all()
        assert {r.person_id for r in rows if r.account_id == account_id} == {
            firm,
            contact,
            staff,
        }
        assert not db.execute(people_reached(world.other_organisation)).all()


def test_the_staff_are_those_of_the_table(cast: Cast, world: World) -> None:
    """Somebody who has left too; nothing of another company."""
    here, gone = cast.person("on the staff"), cast.person("has left")
    with tenant_session(cast.engine, cast.organisation) as db:
        ids = []
        for number, (party, last) in enumerate(
            ((here, None), (gone, date(2027, 1, 31))), 1
        ):
            row = Employee(
                tenant_id=cast.organisation,
                party_id=party,
                employee_code=f"SEEN-{number}",
                employee_name=f"Made-up {number}",
                date_of_joining=date(2026, 1, 1),
                date_of_leaving=last,
            )
            db.add(row)
            db.flush()
            ids.append(row.id)
    e = Employee
    old = sa.select(
        e.tenant_id,
        e.id,
        e.party_id,
        e.employee_name,
        e.department_id,
        e.designation_id,
        e.date_of_joining,
        e.date_of_leaving,
        e.status,
        e.probation_end_date,
        e.confirmation_date,
    ).where(e.tenant_id == cast.organisation)
    with Session(cast.admin) as db:
        rows = db.execute(staff_seen(cast.organisation)).all()
        assert sorted(rows, key=str) == sorted(db.execute(old).all(), key=str)
        assert set(ids) <= {row.id for row in rows}
        assert not db.execute(staff_seen(world.other_organisation)).all()
        assert db.scalars(staff_ids_of(gone)).all() == [ids[1]]
        both = sa.select(Party.id).where(Party.id.in_((here, gone)))
        assert set(db.scalars(staff_ids_of(both))) == set(ids)
