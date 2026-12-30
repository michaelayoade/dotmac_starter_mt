"""What `test_every_kind` needs made before a record can be.

A person or company, a customer and an address have no resource: they are made
by pressing the New of the list they stand on (`samples.new_by`). A person or
company has no New of its own, so a customer's New makes one and the kit takes
the person behind the account.

The other samples are for the kit's cases only (`samples.kit_sample`): a walk
that makes such a record is not touched. The one thing answered here is the
integrator's list of connections, while the record is made.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from dotmac_customers.lists import LIST_SPEC as CUSTOMERS
from dotmac_customers.models import CustomerAccount
from dotmac_customers.pages import ADDRESSES
from dotmac_kernel import channels
from dotmac_kernel.identity_admin import ensure_code_role, ensure_grant, lock_parties
from dotmac_kernel.lists import ListContext
from dotmac_kernel.models import Tenant
from dotmac_kernel.money import Currency
from dotmac_kernel.role_rights import give_staff
from dotmac_kernel.testing import samples
from dotmac_kernel.testing.relationship_conformance import never_removed
from dotmac_media_observations.models import CurrentEntity
from dotmac_media_observations.received import receive
from dotmac_payables.supplier_import import SUPPLIER_KIND
from dotmac_people.models import Employee
from dotmac_staff_workspace.access.service import create_role
from dotmac_subscriptions.models import OfferVersion, OfferVersionPrice
from sqlalchemy import select

from tests.loan_structure import takes_instalments

#: A router's connection, as the integrator names it.
_ROUTER = "routeros-1"


def _made(ctx: ListContext, code: str) -> str:
    """A record of another kind, by somebody who may make that kind."""
    item = samples.resource_named(code)
    assert item is not None, f"no kind {code!r}"
    maker = replace(ctx, permissions=samples.rights_of_kind(item))
    return samples.make_record(maker, item, by_maker=True, below=True)


def _person(ctx: ListContext, n: int) -> Mapping[str, str]:
    return {
        "kind": "person",
        "category": "residential",
        "first_name": "Kit",
        "last_name": f"Person {n}",
        "email": f"kit{n}@example.org",
        # the kit's people are alike on purpose: none of them is a double
        "confirmed_new": "1",
    }


def _behind(ctx: ListContext, account_id: str) -> str:
    account = ctx.db.get(CustomerAccount, UUID(account_id))
    assert account is not None and account.party_id is not None, "no person behind it"
    return str(account.party_id)


def _address(ctx: ListContext, n: int) -> Mapping[str, str]:
    return {
        "customer": samples.press_new(ctx, "customer"),
        "use": "post",
        "place": _made(ctx, "place"),
        "road": f"Kit road {n}",
    }


def _loan(ctx: ListContext, n: int) -> Mapping[str, str]:
    """Money is lent to somebody employed, where a payslip will take it back."""
    employee = ctx.db.get(Employee, UUID(_made(ctx, "employee")))
    assert employee is not None
    person = str(employee.party_id)
    first = (datetime.now(UTC).date().replace(day=1) + timedelta(days=32)).replace(
        day=1
    )
    takes_instalments(
        ctx.db,
        tenant_id=ctx.tenant_id,
        person=person,
        first=first,
        currency=Currency(samples.CURRENCY, 2),
    )
    return {
        "borrower": person,
        "what_for": f"Kit {n}",
        "pay_currency": samples.CURRENCY,
        "amount_lent": "100",
        "interest_way": "none",
        "percent_a_year": "0",
        "month_count": "2",
        "first_due": first.isoformat(),
    }


def _router(ctx: ListContext, n: int) -> Mapping[str, str]:
    return {
        "device_ref": f"kit-nas-{n}",
        "reached_as": "routeros",
        "chosen": _ROUTER,
        "address": "192.0.2.21",
    }


def _router_setting(ctx: ListContext, n: int) -> Mapping[str, str]:
    wanted = (
        '{"values": {"service-name": "kit", "interface": "ether2",'
        ' "authentication": "pap", "one-session-per-host": "yes"}}'
    )
    return {"section": "router_row:pppoe_server:kit", "wanted": wanted}


@contextmanager
def _router_listed() -> Iterator[None]:
    """The integrator says the router's connection is set up."""
    # imported here: the walks take their world from test_every_kind, which
    # reads this module
    from tests.scenarios.equipment import listed

    with listed(_ROUTER):
        yield


def _employed(ctx: ListContext) -> UUID:
    employee = ctx.db.get(Employee, UUID(_made(ctx, "employee")))
    assert employee is not None
    return employee.party_id


def _read(ctx: ListContext, query: Any) -> str:
    """The id of what a sample just made; a made-up one where nothing is saved."""
    found = ctx.db.scalar(query)
    if found is None and samples.unsaved():
        return str(uuid4())
    assert found is not None, "what was just made is not there"
    return str(found)


def _subscription(ctx: ListContext, n: int) -> Mapping[str, str]:
    """A plan that is no add-on, published with a price by its own New."""
    plan = UUID(_made(ctx, "plan"))
    return {
        "price": _read(
            ctx,
            select(OfferVersionPrice.id)
            .join(OfferVersion, OfferVersion.id == OfferVersionPrice.offer_version_id)
            .where(
                OfferVersionPrice.tenant_id == ctx.tenant_id,
                OfferVersion.offer_id == plan,
            ),
        ),
        "tax_category": "exempt",
    }


def _service(ctx: ListContext, n: int) -> Mapping[str, str]:
    return {"subscription": _made(ctx, "subscription")}


def _advert(ctx: ListContext, n: int) -> Mapping[str, str]:
    """An advert a network reported, taken in where a connection hands it in."""
    ref = f"kit-ad-{uuid4().hex}"
    if not samples.unsaved():
        receive(
            ctx.db,
            SimpleNamespace(
                tenant_id=ctx.tenant_id,
                installation_id=uuid4(),
                provider_event_id=ref,
                payload={
                    "platform": "meta",
                    "account": "kit-ads",
                    "ref": ref,
                    "level": "ad",
                    "name": f"Kit advert {n}",
                    "observed_at": ctx.now.isoformat(),
                },
            ),
        )
    return {
        "advert": _read(
            ctx,
            select(CurrentEntity.id).where(
                CurrentEntity.tenant_id == ctx.tenant_id,
                CurrentEntity.entity_ref == ref,
            ),
        )
    }


#: The connection for messages a mailing is made on.
_MAIL = uuid5(NAMESPACE_URL, "kit-mail-connection")


def _mailing(ctx: ListContext, n: int) -> Mapping[str, str]:
    return {"message_channel": str(_MAIL)}


@contextmanager
def _mail_listed() -> Iterator[None]:
    """The integrator says an e-mail connection is set up and on."""
    before = list(channels._CONNECTIONS)
    channels.install_connections(
        lambda db, tenant_id: [
            channels.Connection(_MAIL, "Kit mail", channels.channel("email"), True)
        ]
    )
    try:
        yield
    finally:
        channels._CONNECTIONS[:] = before


def _staff_person(ctx: ListContext, *roles: str) -> str:
    """Somebody employed, given Staff by the kernel's own road to it, and these
    roles declared in code. The access page's command is not used: it asks what
    the one pressing holds in the database, and the kit's person holds nothing
    there."""
    employee = _made(ctx, "employee")
    if samples.unsaved():
        return str(uuid4())
    held = ctx.db.get(Employee, UUID(employee))
    assert held is not None, "no employee was made"
    person = held.party_id
    # a scope of its own: persons are locked once per scope, and a case may make
    # two such records in one session
    with ctx.db.begin_nested():
        lock_parties(ctx.db, tenant_id=ctx.tenant_id, party_ids=(person,))
        give_staff(ctx.db, tenant_id=ctx.tenant_id, party_id=person, road="kit")
        for slug in roles:
            role = ensure_code_role(ctx.db, tenant_id=ctx.tenant_id, slug=slug)
            ensure_grant(
                ctx.db, tenant_id=ctx.tenant_id, party_id=person, role_id=role.id
            )
    return str(person)


def _worker(ctx: ListContext, n: int) -> Mapping[str, str]:
    return {"person": _staff_person(ctx)}


def _asked_for_help(ctx: ListContext, n: int) -> Mapping[str, str]:
    # "agent" is a role that holds inbox.work
    return {"to": _staff_person(ctx, "agent")}


def _job_role(ctx: ListContext, n: int) -> Mapping[str, str]:
    """A role of the company's own, made by the access page's command."""
    slug = f"kit-{uuid4().hex}"
    if not samples.unsaved():
        tenant = ctx.db.get(Tenant, ctx.tenant_id)
        assert tenant is not None, "no organisation"
        create_role(
            ctx.db,
            tenant,
            SimpleNamespace(id=UUID(ctx.actor_id)),  # type: ignore[arg-type]
            slug=slug,
            name=slug,
        )
    return {"role_code": slug}


def _layout(ctx: ListContext, n: int) -> Mapping[str, str]:
    return {"of_kind": SUPPLIER_KIND.code}


#: The action on its own list that is each kind's New.
_NEW_IS = {
    "legal_hold": "place",
    "month_figures": "work_out_month",
    "company_calendar": "new",
    "company_day_off": "add",
    "default_terms": "set",
    "duty": "new",
    "expense_claim_money": "send_to",
    "contractor_work_money": "send_to",
    "payout": "record",
    "publication_release": "publish",
}


def register() -> None:
    samples.own_person(_employed, makes="employee")
    for kind_code, action_code in _NEW_IS.items():
        samples.new_is(kind_code, action_code)
    # New enquiry adds no answer: only the lead-form flow does (D-1772)
    samples.born_apart("lead_form_answer")
    samples.new_by(("customer", "customers.customer"), CUSTOMERS, _person)
    samples.new_by(("party", "party.party"), CUSTOMERS, _person, found=_behind)
    samples.new_by(("address",), ADDRESSES.declared.spec, _address)
    samples.kit_sample("staff_loan", _loan)
    samples.kit_sample("device_access", _router, around=_router_listed)
    samples.kit_sample("device_section", _router_setting)
    samples.kit_sample(
        "subscription", _subscription, rights=("tax.category_code.read",)
    )
    samples.kit_sample("service", _service)
    samples.kit_sample("campaign_advert", _advert)
    samples.kit_sample("campaign", _mailing, around=_mail_listed)
    samples.kit_sample("workforce_member", _worker)
    samples.kit_sample("workforce_worker_skill", _worker)
    samples.kit_sample("job_role", _job_role)
    samples.kit_sample("escalation", _asked_for_help)
    samples.kit_sample(
        "import_layout",
        _layout,
        rights=(SUPPLIER_KIND.permission, *SUPPLIER_KIND.also),
    )
    # a strand end is evidence: a trigger refuses its removal to everybody
    never_removed("mod_fiber.terminations")


__all__ = ["register"]
