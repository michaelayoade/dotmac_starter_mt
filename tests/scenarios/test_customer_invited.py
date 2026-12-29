"""A customer opened by staff is invited to their portal only once they confirmed
an address themselves (a colleague's "verified" is not enough), stays one person,
and sees only their own. Cases beside the journey, whose walk is
test_sign_in_help. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID, uuid4

import pytest
from dotmac_customers import invite, lists
from dotmac_customers.commands import open_customer
from dotmac_customers.contacts import add_contact
from dotmac_customers.contracts import OpenPersonAccount
from dotmac_customers.models import PortalRole
from dotmac_kernel import portal_auth
from dotmac_kernel.access_links import links_of
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.delivery_dispatch import CommunicationDispatch
from dotmac_kernel.list_action import run_action
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.models import Party, PortalAccess
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World
from dotmac_party import directory
from dotmac_party.directory import NewPerson, Reach
from dotmac_party.lists import WAYS
from dotmac_party.manifest import WAYS_CHANGE
from dotmac_party.models import PartyContactPoint
from sqlalchemy import func, select

from tests.scenarios.journey import Held
from tests.scenarios.people import Cast, seen, sees
from tests.scenarios.portal_open import (
    opens_the_customer_portal,
    shuts_the_customer_portal,
)
from tests.scenarios.roles import FRONT, OPEN_CUSTOMER, SETUP
from tests.scenarios.selling import new_customer

_URL = "https://portal.example.com/account/login"


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def test_a_customer_is_invited(cast: Cast) -> None:
    opens_the_customer_portal(cast)
    held = Held()
    key = f"walk:{held.run}"
    address = f"invited-{held.run[:8]}@example.com"
    rights = FRONT | {WAYS_CHANGE}
    with cast.staff("desk", rights) as ctx:
        mine, other = (
            new_customer(ctx, "Walk", name, email=email).account
            for name, email in (
                (f"Invited {held.run[:8]}", address),
                (f"Other {held.run[:8]}", f"other-{held.run[:8]}@example.com"),
            )
        )
        party, account, another = mine.party_id, mine.id, other.id
    with cast.staff("desk", rights) as ctx:
        with pytest.raises(portal_auth.InviteRefused) as refused:
            portal_auth.invite(
                ctx.db,
                tenant_id=ctx.tenant_id,
                audience="customer",
                party_id=party,
                sign_in_url=_URL,
            )
        assert refused.value.code == "unconfirmed", "an unconfirmed address was used"
    with cast.staff("desk", rights) as ctx:
        point = str(
            ctx.db.scalars(
                select(PartyContactPoint.id).where(
                    PartyContactPoint.tenant_id == ctx.tenant_id,
                    PartyContactPoint.party_id == party,
                    PartyContactPoint.normalized_value == address,
                )
            ).one()
        )
        spec = WAYS.declared.spec
        shown = spec.version.read(ctx, point)
        run_action(ctx, spec, "verify", point, {}, shown, key=f"{key}:verify")
    with cast.staff("desk", rights) as ctx:
        with pytest.raises(portal_auth.InviteRefused) as refused:
            portal_auth.invite(
                ctx.db,
                tenant_id=ctx.tenant_id,
                audience="customer",
                party_id=party,
                sign_in_url=_URL,
            )
        assert refused.value.code == "unconfirmed", "a colleague's word was enough"
    with cast.staff("desk", rights) as ctx:
        # stood in: the person confirming the address by their own code
        directory.record_own_confirmation(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            party_id=party,
            channel="email",
            value=address,
        )
    with cast.staff("desk", rights) as ctx:
        people = ctx.db.scalar(select(func.count()).select_from(Party))
        done = portal_auth.invite(
            ctx.db,
            tenant_id=ctx.tenant_id,
            audience="customer",
            party_id=party,
            sign_in_url=_URL,
        )
        assert (done.party_id, done.address) == (party, address)
        assert ctx.db.scalar(select(func.count()).select_from(Party)) == people
    with cast.outside("customer", party) as ctx:
        sees(ctx, "customer", account)
        assert seen(ctx, "customer", another) is None, "they see somebody else"


def test_the_customers_own_person_confirms_first(
    cast: Cast, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No switch for the customer's own person, but no sign-in before they
    confirmed: the press sends the link that asks them."""
    opens_the_customer_portal(cast)
    held = Held()
    address = f"own-{held.run[:8]}@example.com"
    # stood in: the installation's own address
    monkeypatch.setattr(invite, "app_address", lambda *a: "https://walk.example")
    rights = FRONT | {"customers.account.signin"}
    with cast.staff("desk", rights) as ctx:
        account = new_customer(
            ctx, "Walk", f"Own {held.run[:8]}", email=address
        ).account
        account_id, party = account.id, account.party_id
    with cast.staff("desk", rights) as ctx:
        contact = add_contact(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            can=ctx.can,
            actor=ctx.actor.id,
            account_id=account_id,
            person=party,
        )
        # their own person is invited on the customer, not on a contact
        with pytest.raises(ActionRefused) as said:
            invite.invite(ctx, contact.id, {})
        assert said.value.word == invite.OWN_HERE, said.value
    with cast.staff("keeper", rights | {invite.INVITE_RIGHT}) as ctx:
        invite.invite_own(ctx, account_id, "")
        assert not ctx.db.scalars(
            select(PortalAccess).where(PortalAccess.party_id == party)
        ).all(), "a sign-in before they confirmed"
        [link] = links_of(
            ctx.db,
            tenant_id=ctx.tenant_id,
            purpose=invite.CONFIRM_OWN.code,
            record_id=account_id,
        )
        assert link.ended_at is None and link.address == address


def test_a_new_customer_is_invited_in_the_same_save(
    cast: Cast, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The tick on "New customer": the address is kept and its owner is asked.
    No sign-in before their yes; no tick without the right."""
    opens_the_customer_portal(cast)
    held = Held()
    address = f"new-{held.run[:8]}@example.com"
    monkeypatch.setattr(invite, "app_address", lambda *a: "https://walk.example")
    values = {
        "kind": "person",
        "first_name": "Walk",
        "last_name": f"New {held.run[:8]}",
        "email": address,
        "confirmed_new": "1",
        "invite": '["yes"]',
    }
    with cast.staff("desk", FRONT) as ctx:
        assert lists._invite_box(ctx) == []
        with pytest.raises(ActionRefused):
            lists.CREATE.command(ctx, "", values, None)
    with cast.staff("care", FRONT | {invite.INVITE_RIGHT}) as ctx:
        assert lists._invite_box(ctx), "the tick is not offered"
        account_id = UUID(lists.CREATE.command(ctx, "", values, None))
        [link] = links_of(
            ctx.db,
            tenant_id=ctx.tenant_id,
            purpose=invite.CONFIRM_OWN.code,
            record_id=account_id,
        )
        assert link.ended_at is None and link.address == address
        assert not ctx.db.scalars(
            select(PortalAccess).where(PortalAccess.email == address)
        ).all(), "a sign-in before they confirmed"
        # the history says who typed the new address
        party = ctx.db.scalars(
            select(PartyContactPoint.party_id).where(
                PartyContactPoint.tenant_id == ctx.tenant_id,
                PartyContactPoint.normalized_value == address,
            )
        ).one()
        by = [by for *_, by in directory.ways_held(ctx.db, ctx.tenant_id, party)]
        assert by == [ctx.actor.id]


def test_a_yes_does_not_open_a_sign_in_withdrawn_meanwhile(
    cast: Cast, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Staff without the right to open a withdrawn sign-in pressed; it was
    withdrawn before the owner answered."""
    opens_the_customer_portal(cast)
    held = Held()
    address = f"gone-{held.run[:8]}@example.com"
    monkeypatch.setattr(invite, "app_address", lambda *a: "https://walk.example")
    with cast.staff("keeper", FRONT | {invite.INVITE_RIGHT}) as ctx:
        account = open_customer(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            actor_party_id=ctx.actor.id,
            command=OpenPersonAccount(
                "Walk", f"Gone {held.run[:8]}", confirmed_new=True, email=address
            ),
        ).account
        account_id, party = account.id, account.party_id
        invite.invite_own(ctx, account_id, "")
    with cast.staff("desk", FRONT) as ctx:
        ctx.db.add(
            PortalAccess(
                id=uuid4(),
                tenant_id=ctx.tenant_id,
                audience="customer",
                party_id=party,
                email=address,
                is_active=False,
            )
        )
        ctx.db.flush()
        with pytest.raises(invite.LinkRefused):
            invite._answered(
                ctx.db,
                ctx.tenant_id,
                invite.CONFIRM_OWN,
                account_id,
                {"answer": "yes"},
            )
        assert not ctx.db.scalars(
            select(PortalAccess.is_active).where(PortalAccess.party_id == party)
        ).one()


def test_invite_pressed_on_a_contact_whose_address_is_not_confirmed(
    cast: Cast, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D-1208: the press sends the link that asks the owner, to the address staff
    keep."""
    opens_the_customer_portal(cast)
    held = Held()
    address = f"asked-{held.run[:8]}@example.com"
    # stood in: the installation's own address
    monkeypatch.setattr(invite, "app_address", lambda *a: "https://walk.example")
    with cast.staff("setup", SETUP | set(OPEN_CUSTOMER)) as ctx:
        scope = TenantScope(ctx.tenant_id)
        account = new_customer(ctx, "Walk", f"Held {held.run[:8]}").account
        contact = add_contact(
            ctx.db,
            scope=scope,
            can=ctx.can,
            actor=ctx.actor.id,
            account_id=account.id,
            person=NewPerson(
                "Made-up", "Asked", reach=(Reach("email", address),), confirmed_new=True
            ),
        )
        contact_id = contact.id
        upsert_by_key(
            ctx.db,
            SettingDomain("customers"),
            "portal_invite_contacts",
            "true",
            tenant_id=ctx.tenant_id,
        )
        ctx.db.add(
            PortalRole(
                id=uuid4(),
                tenant_id=ctx.tenant_id,
                account_id=account.id,
                person_party_id=contact.party_id,
                role="requests",
                status="active",
            )
        )
    with cast.staff("keeper", FRONT | {"customers.account.signin"}) as ctx:
        invite.invite(ctx, contact_id, {})
        [link] = links_of(
            ctx.db,
            tenant_id=ctx.tenant_id,
            purpose=invite.CONFIRM.code,
            record_id=contact_id,
        )
        assert link.ended_at is None and link.address == address


def test_nobody_is_invited_to_a_shut_portal(
    cast: Cast, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Refused in the shared place and on the customer's press: no sign-in,
    nobody asked, nothing mailed."""
    shuts_the_customer_portal(cast)
    held = Held()
    confirmed = f"shut-{held.run[:8]}@example.com"
    unasked = f"unasked-{held.run[:8]}@example.com"
    monkeypatch.setattr(invite, "app_address", lambda *a: "https://walk.example")
    rights = FRONT | {"customers.account.signin", invite.INVITE_RIGHT}
    with cast.staff("desk", rights) as ctx:
        mine, asked = (
            open_customer(
                ctx.db,
                scope=TenantScope(ctx.tenant_id),
                actor_party_id=ctx.actor.id,
                command=OpenPersonAccount(
                    "Walk", name, confirmed_new=True, email=email
                ),
            ).account
            for name, email in (
                (f"Shut {held.run[:8]}", confirmed),
                (f"Unasked {held.run[:8]}", unasked),
            )
        )
        party, asked_id, asked_party = mine.party_id, asked.id, asked.party_id
        directory.record_own_confirmation(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            party_id=party,
            channel="email",
            value=confirmed,
        )
    mailed = select(CommunicationDispatch.address).where(
        CommunicationDispatch.address.in_((confirmed, unasked))
    )
    with cast.staff("desk", rights) as ctx:
        before = ctx.db.scalars(mailed).all()
        with pytest.raises(portal_auth.InviteRefused) as refused:
            portal_auth.invite(
                ctx.db,
                tenant_id=ctx.tenant_id,
                audience="customer",
                party_id=party,
                sign_in_url=_URL,
            )
        assert refused.value.code == "portal_shut"
        with pytest.raises(ActionRefused) as said:
            invite.invite_own(ctx, asked_id, "")
        assert said.value.word == invite.PORTAL_SHUT, said.value
        assert not links_of(
            ctx.db,
            tenant_id=ctx.tenant_id,
            purpose=invite.CONFIRM_OWN.code,
            record_id=asked_id,
        ), "somebody was asked"
        assert not ctx.db.scalars(
            select(PortalAccess).where(PortalAccess.party_id.in_((party, asked_party)))
        ).all()
        assert ctx.db.scalars(mailed).all() == before, "something was mailed"
