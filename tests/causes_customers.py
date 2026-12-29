"""The causes of the steps of a customer account and of a change of place."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext
from dataclasses import replace
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID

import sqlalchemy as sa
from dotmac_customers import (
    addresses,
    close_unused,
    commands,
    contacts,
    lists,
    pays_for,
    place_changes,
    point_lookup_link,
    points,
    service,
)
from dotmac_customers.models import (
    AccountStatus,
    CustomerAccount,
    CustomerAddress,
    PortalRole,
)
from dotmac_customers.points import LOOKUP
from dotmac_integration.live import NotConnected
from dotmac_kernel import record_actions
from dotmac_kernel.audit_record import job_run
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.commands import Key
from dotmac_kernel.datasets import OWN
from dotmac_kernel.lists import ListContext
from dotmac_kernel.places import Level, Place
from dotmac_kernel.testing import samples
from dotmac_kernel.testing.kind_conformance import World, arranged, rights_of_kind
from dotmac_work_orders import visit_place_link
from dotmac_work_orders.models import WorkOrder

from tests.causes_kit import Recipe, a_person, setting


def _account(
    ctx: ListContext, status: str = "new", party: UUID | None = None
) -> CustomerAccount:
    row = CustomerAccount(
        tenant_id=ctx.tenant_id,
        account_number=f"KIT-{uuid.uuid4().hex[:8]}".upper(),
        display_name="Kit",
        party_id=party,
        status=AccountStatus(status),
    )
    with arranged(CustomerAccount):
        ctx.db.add(row)
        ctx.db.flush()
    return row


def _moved(status: str, target: str) -> Callable[[World], str]:
    """The module's own function for every move of an account."""

    def make(world: World) -> str:
        with world.context(world.organisation, frozenset()) as ctx:
            row = _account(ctx, status)
            service.move_account(ctx.db, row, AccountStatus(target))
            ctx.db.flush()
            return str(row.id)

    return make


def _never_used(world: World) -> str:
    """Asked by the job that closes what a plan choice made and nobody used."""
    with world.context(world.organisation, frozenset()) as ctx:
        row = _account(ctx)
        with job_run("sales.accept_plan_choices"):
            kept = close_unused.close_unused(
                ctx.db,
                scope=TenantScope(ctx.tenant_id),
                account_id=row.id,
                reason="Kit",
            )
        assert not kept, kept
        return str(row.id)


def _area(ctx: ListContext) -> UUID:
    """A local government under a state of a country."""
    parent: UUID | None = None
    for level in (Level.COUNTRY, Level.STATE, Level.LOCAL_GOVERNMENT):
        place = Place(
            tenant_id=ctx.tenant_id,
            name=f"Kit {uuid.uuid4().hex[:8]}",
            level=level,
            parent=parent,
            active=True,
        )
        ctx.db.add(place)
        ctx.db.flush()
        parent = place.id
    assert parent is not None
    return parent


def _address(ctx: ListContext) -> CustomerAddress:
    """An address of a new customer, added by the module's own service."""
    account = _account(ctx, "active", a_person(ctx))
    return addresses.add_address(
        ctx.db,
        scope=TenantScope(ctx.tenant_id),
        actor=UUID(ctx.actor_id),
        account_id=account.id,
        use_code=sorted(points.by_code(points.ADDRESS_USES_POINT))[0],
        values=addresses.AddressValues(_area(ctx), "1 Kit Road"),
    )


def _asked_on_a_visit(ctx: ListContext) -> tuple[UUID, WorkOrder, UUID]:
    """A running visit of a customer with one address: the request to say what
    is wrong there, as it is opened for the installer."""
    address = _address(ctx)
    account = ctx.db.get(CustomerAccount, address.account_id)
    assert account is not None and account.party_id is not None
    customer, installer = account.party_id, a_person(ctx)
    item = samples.resource_of_kind("visit")
    assert item is not None
    may = replace(ctx, permissions=rights_of_kind(item))
    visit = ctx.db.get(WorkOrder, UUID(samples.make_record(may, item)))
    assert visit is not None
    with arranged(WorkOrder):
        visit.customer_id, visit.installer_id = customer, installer
        visit.status = "in_progress"
        ctx.db.flush()
    # the door asks the visit's gate, which says no while the link is off
    with setting(ctx, visit_place_link.ON, True):
        visit_place_link.open_request(ctx, WorkOrder, "", visit.id, None)
    asked = place_changes._asking(ctx.db, ctx.tenant_id, visit.id)
    assert asked, "the visit opened no request"
    return asked[0].id, visit, installer


def _said_on_visit(world: World) -> str:
    """The installer says it on their own page of the running visit, so it
    waits for somebody."""
    with world.context(world.organisation, frozenset()) as ctx:
        made, _visit, installer = _asked_on_a_visit(ctx)
        theirs = replace(ctx, actor_id=str(installer), audience=OWN)
        with setting(ctx, visit_place_link.ON, True):
            place_changes._propose(theirs, made, key=None, values={"road": "Kit Road"})
        return str(made)


def _visit_over(world: World) -> str:
    with world.context(world.organisation, frozenset()) as ctx:
        made, visit, _installer = _asked_on_a_visit(ctx)
        with arranged(WorkOrder):
            visit.status = "completed"
            ctx.db.flush()
        visit_place_link.close_requests(ctx, WorkOrder, "", visit.id, None)
        return str(made)


def _needs_nobody(world: World) -> str:
    """Staff note a new street; by the company's setting nobody need accept."""
    with world.context(world.organisation, frozenset()) as ctx:
        address = _address(ctx)
        made = uuid.uuid4()
        place_changes._make(
            ctx,
            made,
            {
                "account_id": str(address.account_id),
                "address_id": str(address.id),
                "street": "Kit Road",
            },
        )
        return str(made)


def _looked_up(answers: bool) -> Callable[[World], str]:
    """A question to the map supplier; the supplier's answer, or none where
    nothing is connected, is given here."""

    def make(world: World) -> str:
        with world.context(world.organisation, frozenset()) as ctx:
            address = _address(ctx)
            row = place_changes.CustomerPlaceChange(
                tenant_id=ctx.tenant_id,
                account_id=address.account_id,
                address_id=address.id,
                reference=LOOKUP,
                source=place_changes.STAFF_SOURCE,
                status=place_changes.PlaceState.ASKED,
                proposed_by=UUID(ctx.actor_id),
            )
            ctx.db.add(row)
            ctx.db.flush()
            found = SimpleNamespace(
                latitude=Decimal("1.000000"),
                longitude=Decimal("1.000000"),
                exact=True,
                label="Kit",
            )

            def live(*args: object) -> object:
                if not answers:
                    raise NotConnected("kit")
                client = SimpleNamespace(find=lambda words: found)
                return SimpleNamespace(client=client)

            sessions = SimpleNamespace(transaction=lambda: nullcontext(ctx.db))
            with patch.object(point_lookup_link, "live_client", live):
                point_lookup_link._look(sessions, ctx.tenant_id, row.id)
            return str(row.id)

    return make


def _staff(ctx: ListContext) -> ListContext:
    """For a press that names who pressed."""
    return replace(ctx, actor=SimpleNamespace(id=UUID(ctx.actor_id)))


def _close(ctx: ListContext, account: UUID) -> None:
    """The customer is closed, as every road closes them."""
    commands.change_customer_status(
        ctx.db,
        scope=TenantScope(ctx.tenant_id),
        actor_party_id=UUID(ctx.actor_id),
        account_id=account,
        target=AccountStatus.CLOSED,
    )


def _given(ctx: ListContext, company: UUID | None = None) -> PortalRole:
    """A person given one thing of one account in the portal."""
    row = PortalRole(
        tenant_id=ctx.tenant_id,
        account_id=_account(ctx, "active", company).id,
        person_party_id=a_person(ctx),
        role="money",
    )
    ctx.db.add(row)
    ctx.db.flush()
    return row


def _contact_ended(world: World) -> str:
    """Party's page ends the company's contact."""
    with world.context(world.organisation, frozenset()) as ctx:
        company = a_person(ctx)
        given = _given(ctx, company)
        contacts.company_contact_ended(
            ctx.db, ctx.tenant_id, company, given.person_party_id
        )
        return str(given.id)


def _persons_merged(world: World) -> str:
    """Party's merge of the person who was given something."""
    with world.context(world.organisation, frozenset()) as ctx:
        given = _given(ctx)
        contacts.merge_portal(
            ctx.db, ctx.tenant_id, a_person(ctx), given.person_party_id
        )
        return str(given.id)


def _portal_account_closed(world: World) -> str:
    with world.context(world.organisation, frozenset()) as ctx:
        given = _given(ctx)
        _close(ctx, given.account_id)
        return str(given.id)


def _sign_ins_withdrawn(world: World) -> str:
    """The press that withdraws every sign-in of the customer."""
    with world.context(world.organisation, frozenset()) as ctx:
        given = _given(ctx)
        lists._sign_in(True)(_staff(ctx), str(given.account_id), {}, None)
        return str(given.id)


@contextmanager
def _paying_offered() -> Iterator[None]:
    """The switch is answered: nothing can switch it on yet (D-920)."""
    with patch.object(
        pays_for,
        "resolve",
        lambda db, spec, **_: True if spec is pays_for.SWITCH else spec.default,
    ):
        yield


def _agreement(ctx: ListContext) -> pays_for.PaysFor:
    """Staff's new agreement, asked."""
    row = pays_for.PaysFor(
        tenant_id=ctx.tenant_id,
        payer_id=_account(ctx, "active").id,
        customer_id=_account(ctx, "active").id,
    )
    ctx.db.add(row)
    ctx.db.flush()
    return row


def _pressed(
    ctx: ListContext, model: type, step: str, record: UUID, **answers: str
) -> None:
    may = replace(
        _staff(ctx),
        permissions=frozenset(
            {"customers.read", "customers.manage", pays_for.READ, pays_for.CHANGE}
        )
        | {pays_for.READ_PAYING},
    )
    record_actions.carry_out(
        may,
        model,
        step,
        record,
        key=Key("form", f"kit:{uuid.uuid4().hex}"),
        values=answers or None,
    )


def _agreed_one(ctx: ListContext) -> tuple[pays_for.PaysFor, UUID]:
    """Agreed by staff's press; the payer's row, which that lists, is second."""
    row = _agreement(ctx)
    _pressed(ctx, pays_for.PaysFor, "agree", row.id, how="Kit")
    theirs = ctx.db.scalar(
        sa.select(pays_for.PayingFor.id).where(
            pays_for.PayingFor.tenant_id == ctx.tenant_id,
            pays_for.PayingFor.pays_for_id == row.id,
        )
    )
    assert theirs is not None, "the agreement is on no payer's list"
    return row, theirs


def _customer_agreed(world: World) -> str:
    with (
        world.context(world.organisation, frozenset()) as ctx,
        _paying_offered(),
    ):
        return str(_agreed_one(ctx)[1])


def _agreement_ended(world: World) -> str:
    with (
        world.context(world.organisation, frozenset()) as ctx,
        _paying_offered(),
    ):
        row, theirs = _agreed_one(ctx)
        _pressed(ctx, pays_for.PaysFor, "end", row.id)
        return str(theirs)


def _payer_stopped(world: World) -> str:
    with (
        world.context(world.organisation, frozenset()) as ctx,
        _paying_offered(),
    ):
        row, theirs = _agreed_one(ctx)
        _pressed(ctx, pays_for.PayingFor, "stop", theirs)
        return str(row.id)


def _paid_for_closed(world: World) -> str:
    with (
        world.context(world.organisation, frozenset()) as ctx,
        _paying_offered(),
    ):
        row = _agreement(ctx)
        _close(ctx, row.customer_id)
        return str(row.id)


def _payer_closed(world: World) -> str:
    """An ask nobody has looked up yet, and the payer is closed."""
    with world.context(world.organisation, frozenset()) as ctx:
        row = pays_for.PayingFor(
            tenant_id=ctx.tenant_id,
            payer_id=_account(ctx, "active").id,
            number="KIT-NOBODY",
        )
        ctx.db.add(row)
        ctx.db.flush()
        _close(ctx, row.payer_id)
        return str(row.id)


RECIPES: tuple[Recipe, ...] = (
    ("customer", "close_unused", "never_used", _never_used),
    ("customer", "set_active", "account_step", _moved("suspended", "active")),
    ("customer", "set_suspended", "account_step", _moved("active", "suspended")),
    ("customer", "set_blocked", "account_step", _moved("active", "blocked")),
    ("customer", "set_disabled", "account_step", _moved("active", "disabled")),
    ("customer", "set_closed", "account_step", _moved("active", "closed")),
    ("customer", "set_reopened", "account_step", _moved("closed", "active")),
    ("customer", "set_returned", "account_step", _moved("closed", "new")),
    ("place_change", "propose", "said_on_visit", _said_on_visit),
    ("place_change", "propose", "map_answered", _looked_up(True)),
    ("place_change", "accept", "needs_nobody", _needs_nobody),
    ("place_change", "drop", "visit_over", _visit_over),
    ("place_change", "drop", "nothing_found", _looked_up(False)),
    ("portal_role", "end", "contact_ended", _contact_ended),
    ("portal_role", "end", "persons_merged", _persons_merged),
    ("portal_role", "end", "account_closed", _portal_account_closed),
    ("portal_role", "end", "sign_in_withdrawn", _sign_ins_withdrawn),
    ("paying_for", "agreed", "customer_agreed", _customer_agreed),
    ("paying_for", "stop", "agreement_ended", _agreement_ended),
    ("paying_for", "stop", "account_closed", _payer_closed),
    ("pays_for", "end", "payer_stopped", _payer_stopped),
    ("pays_for", "end", "account_closed", _paid_for_closed),
)
