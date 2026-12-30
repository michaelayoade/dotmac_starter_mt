"""A company contact's phone is read and changed by who buys from the company,
and by nobody who may not see all that the person stands behind (D-1433).
Written new, not run."""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from dotmac_customers.commands import OpenCompanyAccount, open_customer
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.dataset_query import DatasetQuery
from dotmac_kernel.datasets import Use, Viewer
from dotmac_kernel.list_action import run_action
from dotmac_kernel.lists import rights_of
from dotmac_kernel.models import PortalAccess
from dotmac_kernel.testing.kind_conformance import World
from dotmac_party import directory, lists, openers
from dotmac_party.contracts import PartyChangeRefused
from dotmac_party.lists import WAYS
from dotmac_party.models import CompanyContact, PartyContactPoint
from dotmac_people.models import EmployeeStatus

from tests.scenarios.journey import Held, kind, make
from tests.scenarios.people import Cast
from tests.scenarios.test_choosing_a_colleague import _staff


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _phones(ctx, person: UUID) -> list[str]:
    return list(
        ctx.db.scalars(
            sa.select(PartyContactPoint.display_value).where(
                PartyContactPoint.tenant_id == ctx.tenant_id,
                PartyContactPoint.party_id == person,
                PartyContactPoint.channel_type == "phone",
            )
        )
    )


def test_the_clerk_changes_a_contacts_phone(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    with cast.acting("payables", "payables_clerk") as ctx:
        make(
            ctx,
            held,
            f"{key}:supplier",
            "supplier",
            "supplier",
            given={"name": f"Ducts {held.run}", "payment_days": "30"},
        )
        terms = ctx.db.get(kind("supplier").model, held.ids["supplier"])
        make(
            ctx,
            held,
            f"{key}:contact",
            "contact",
            "company_contact",
            given={
                "company_party_id": str(terms.supplier),
                "first_name": "Uche",
                "last_name": held.run,
                "phone": "+2340000000001",
            },
        )
    with cast.acting("payables", "payables_clerk") as ctx:
        person = ctx.db.get(CompanyContact, UUID(held.ids["contact"])).person_party_id
        point = ctx.db.scalar(
            sa.select(PartyContactPoint.id).where(
                PartyContactPoint.tenant_id == ctx.tenant_id,
                PartyContactPoint.party_id == person,
            )
        )
        spec = WAYS.declared.spec
        run_action(
            ctx,
            spec,
            "change",
            str(point),
            {"new_value": "+2340000000002"},
            spec.version.read(ctx, str(point)),
            key=f"{key}:change",
        )
        assert _phones(ctx, person) == ["+2340000000002"]


def _supplier_contact(cast: Cast, held: Held, **person: str) -> str:
    """A supplier with one contact: a new person, or ``existing_person``."""
    key = f"walk:{held.run}"
    with cast.acting("payables", "payables_clerk") as ctx:
        make(
            ctx,
            held,
            f"{key}:supplier",
            "supplier",
            "supplier",
            given={"name": f"Ducts {uuid4().hex[:8]}", "payment_days": "30"},
        )
        terms = ctx.db.get(kind("supplier").model, held.ids["supplier"])
        make(
            ctx,
            held,
            f"{key}:contact",
            "contact",
            "company_contact",
            given={"company_party_id": str(terms.supplier), **person},
        )
    return held.ids["contact"]


def _new(held: Held) -> dict[str, str]:
    return {"first_name": "Uche", "last_name": held.run, "phone": "+2340000000001"}


def _person(ctx, contact: str) -> UUID:
    return ctx.db.get(CompanyContact, UUID(contact)).person_party_id


def _seen(ctx, person: UUID) -> bool:
    """Whether the list "Phones and e-mails" answers this person's ways."""
    viewer = Viewer(UUID(ctx.actor_id), ctx.can, ctx.audience, db=ctx.db)
    only = {"party_id": str(person)}
    query = DatasetQuery(viewer, ("id",), only, None, 5, road=Use.LIST)
    reader = lists.WAYS_DATA.reader
    return bool(reader.page(ctx.db, TenantScope(ctx.tenant_id), query).rows)


def _change_refused(ctx, person: UUID) -> None:
    with pytest.raises(PartyChangeRefused):
        directory.add_contact_value(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            can=ctx.can,
            actor=ctx.actor.id,
            through=openers.through_any(ctx.db, ctx.tenant_id, person, ctx.can),
            party_id=person,
            channel="phone",
            value="+2340000000009",
        )


def test_a_colleague_chosen_as_a_contact_shows_no_phone(cast: Cast) -> None:
    colleague = _staff(cast, EmployeeStatus.ACTIVE)
    contact = _supplier_contact(cast, Held(), existing_person=str(colleague))
    with cast.acting("payables", "payables_clerk") as ctx:
        person = _person(ctx, contact)
        assert not _seen(ctx, person)
        _change_refused(ctx, person)


def test_an_ended_contact_shows_no_phone(cast: Cast) -> None:
    held = Held()
    contact = _supplier_contact(cast, held, **_new(held))
    with cast.acting("payables", "payables_clerk") as ctx:
        person = _person(ctx, contact)
        ctx.db.get(CompanyContact, UUID(contact)).active = False
        ctx.db.flush()
        assert not _seen(ctx, person)
        _change_refused(ctx, person)


def test_somebody_who_signs_in_is_not_changed(cast: Cast) -> None:
    held = Held()
    contact = _supplier_contact(cast, held, **_new(held))
    with cast.acting("payables", "payables_clerk") as ctx:
        person = _person(ctx, contact)
        ctx.db.add(
            PortalAccess(
                tenant_id=ctx.tenant_id,
                party_id=person,
                audience="customer",
                email=f"{held.run}@example.test",
                is_active=True,
            )
        )
        ctx.db.flush()
        _change_refused(ctx, person)


def test_a_customers_contact_stays_hidden_from_the_clerk(cast: Cast) -> None:
    held = Held()
    with cast.acting("sales", "sales") as ctx:
        scope = TenantScope(ctx.tenant_id)
        company = open_customer(
            ctx.db,
            scope=scope,
            actor_party_id=ctx.actor.id,
            command=OpenCompanyAccount(f"Buyer {held.run}", confirmed_new=True),
        ).account.party_id
        person = directory.make_person(
            ctx.db,
            scope=scope,
            can=ctx.can,
            actor=ctx.actor.id,
            person=directory.NewPerson(
                "Ngozi",
                held.run,
                reach=(directory.Reach("phone", "+2340000000003"),),
                confirmed_new=True,
            ),
        )
        ctx.db.add(
            CompanyContact(
                tenant_id=ctx.tenant_id,
                company_party_id=company,
                person_party_id=person,
            )
        )
        ctx.db.flush()
    with cast.acting("payables", "payables_clerk") as ctx:
        assert not _seen(ctx, person)


def test_the_page_looks_up_what_a_change_asks(cast: Cast) -> None:
    """D-1448: a press with only the codes the page looks up."""
    held = Held()
    contact = _supplier_contact(cast, held, **_new(held))
    with cast.acting("payables", "payables_clerk") as ctx:
        person = _person(ctx, contact)
        spec = lists.WAYS.declared.spec
        looked_up = {spec.read, *spec.reader.permissions} | {
            right for one in spec.actions for right in rights_of(one.permission)
        }

        def pressed(code: str) -> bool:
            return code in looked_up and ctx.can(code)

        openers.require_way_change(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            party_id=person,
            through=openers.through_any(ctx.db, ctx.tenant_id, person, pressed),
            can=pressed,
        )
