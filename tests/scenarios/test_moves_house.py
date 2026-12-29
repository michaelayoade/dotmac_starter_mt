"""A customer moves house: the new address, the move agreed, the visit made,
planned and done, the old device left there and fetched by a second visit, and
the service carried to the new place.

Customer service asks the move and its lead agrees it; the planner plans, the
field technician does the visits, the network operator records the device. A
fee for moving is agreed and, charging switched on, asked and paid by one
invoice from money paid before. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_billing.models import BillingDocument
from dotmac_customers import points
from dotmac_customers.addresses import AddressValues, add_address
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.commands import tenant_session
from dotmac_kernel.testing.kind_conformance import World
from dotmac_money_flows import charge_state
from dotmac_pon_access.models import Ont
from dotmac_pon_access.visits import visit_done as device_hears_the_visit
from dotmac_service_changes.charged import fee_key
from dotmac_service_changes.events import visit_done as move_hears_the_visit
from dotmac_service_changes.models import ServiceChangeRequest
from dotmac_service_changes.settings import MOVE_CURRENCY, MOVE_FEE, MOVE_TAX
from dotmac_services.models import ServiceInstance
from dotmac_work_orders.models import WorkOrder
from sqlalchemy import select

from tests.scenarios.charging_pressed import run_charges
from tests.scenarios.equipment import StandIn, login_for, on, run, sends_to
from tests.scenarios.first_device import gives
from tests.scenarios.journey import Held, Missing, act, carry_out, gap, make
from tests.scenarios.people import Cast, balance
from tests.scenarios.relaying import relay
from tests.scenarios.roles import FINANCE
from tests.scenarios.running import paying_customer
from tests.scenarios.selling import _pay

_DESK = ("the desk", "agent")
_LEAD = ("the desk lead", "supervisor")
_PLANNER = ("planner", "planner")
_TECHNICIAN = ("technician", "field_technician")
_OPERATOR = ("network operator", "network_operator")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _a_lent_device(cast: Cast, held: Held, key: str, service: UUID) -> str:
    """The company's own device, recorded and given to the service."""
    serial = f"ONT{held.run[:8]}".upper()
    for name, code, given in (
        (
            "olt",
            "olt",
            {
                "code": f"olt-{held.run[:8]}",
                "name": "Made-up OLT",
                "management_ref": f"mgmt-{held.run[:8]}",
                "vendor_family": "Made",
            },
        ),
        (
            "port",
            "pon_port",
            {"slot": "1", "port": "1", "label": "0/1/1", "capacity": "32"},
        ),
        (
            "device",
            "customer_device",
            {
                "device_kind": "ont",
                "serial_number": serial,
                "vendor_family": "Made",
                "registration_ref": "1",
            },
        ),
    ):
        if name == "port":
            given["olt_id"] = held.ids["olt"]
        if name == "device":
            given["pon_port_id"] = held.ids["port"]
        with cast.acting(*_OPERATOR) as ctx:
            make(ctx, held, f"{key}:{name}", name, code, given=given)
    gives(cast, held, key, service, serial)
    return serial


def _does_the_visit(cast: Cast, held: Held, key: str, visit: str, old: str) -> None:
    """Planned for now, started and completed; ``old``: what became of the
    device that was there."""
    with cast.acting(*_PLANNER) as ctx:
        when = {
            "set_scheduled_start": ctx.now.isoformat(),
            "set_scheduled_end": (ctx.now + timedelta(hours=2)).isoformat(),
        }
        act(ctx, held, f"{key}:plan", visit, "visit", "plan", values=when)
    with cast.acting(*_TECHNICIAN) as ctx:
        act(ctx, held, f"{key}:start", visit, "visit", "start")
    with cast.acting(*_TECHNICIAN) as ctx:
        said = {"set_old_device": old}
        act(ctx, held, f"{key}:done", visit, "visit", "complete", values=said)


@pytest.mark.journey("J2", "J8")
def test_a_customer_moves_house(cast: Cast, reaches_nobody: None) -> None:
    held = Held()
    key = f"walk:{held.run}"
    service = paying_customer(cast, held, key, by_run=True)
    # the money for the move's fee, paid before
    held.ids["pay_amount"] = "5.00"
    with cast.staff("finance", FINANCE) as ctx:
        _pay(ctx, held, f"{key}:fee-money")
    del held.ids["pay_amount"]
    with cast.staff("finance", FINANCE) as ctx:
        assert balance(ctx, held.ids["account:customer_credit"]) == -Decimal("5.00")
    far = StandIn()
    sends_to(cast, held, key, "radius-1")
    cast.run_job("services", "run_services")
    name = login_for(cast, held, key, service)
    run(cast, far)
    assert far.logins(name) and on(far.logins(name)[-1]), "no line before the move"
    serial = _a_lent_device(cast, held, f"{key}:device", service)
    with tenant_session(cast.engine, cast.organisation) as db:
        for spec, value in (
            (MOVE_FEE, "5.00"),
            (MOVE_CURRENCY, "NGN"),
            (MOVE_TAX, held.ids.get("tax_category", "none")),
        ):
            upsert_by_key(db, spec.domain, spec.key, value, tenant_id=cast.organisation)
    with cast.acting(*_DESK) as ctx:
        use = sorted(points.by_code(points.ADDRESS_USES_POINT))[0]
        for spot, street in (("old", "1 Old Road"), ("new", "2 New Road")):
            held.ids[spot] = str(
                add_address(
                    ctx.db,
                    scope=TenantScope(ctx.tenant_id),
                    actor=UUID(ctx.actor_id),
                    account_id=UUID(held.ids["customer"]),
                    use_code=use,
                    values=AddressValues(UUID(held.ids["area"]), street),
                ).id
            )
    with cast.acting(*_DESK) as ctx:
        make(
            ctx,
            held,
            f"{key}:change",
            "change",
            "change_request",
            given={
                "customer_id": held.ids["customer"],
                "service_said": str(service),
                "requested_offer_reference": "",
                "new_address": held.ids["new"],
                "served_site": "",
            },
        )
    change = UUID(held.ids["change"])

    def request(ctx):  # type: ignore[no-untyped-def]
        return ctx.db.get(ServiceChangeRequest, change, populate_existing=True)

    with cast.acting(*_LEAD) as ctx:
        said = request(ctx).price_said
        assert "NGN 5.00" in said, "the fee is not in the price"
        carry_out(
            ctx,
            ServiceChangeRequest,
            "confirm",
            change,
            key=f"{key}:confirm",
            values={"agreed": said},
        )
    with cast.acting(*_DESK) as ctx:
        carry_out(
            ctx, ServiceChangeRequest, "make_visit", change, key=f"{key}:make-visit"
        )
        held.ids["move-visit"] = str(
            ctx.db.scalars(
                select(WorkOrder.id).where(WorkOrder.change_request_id == change)
            ).one()
        )
    _does_the_visit(cast, held, f"{key}:move", "move-visit", "left")
    relay(cast, "work_orders.installation.ready.v1", move_hears_the_visit)
    relay(cast, "work_orders.visit.done.v1", device_hears_the_visit)
    # nobody presses "apply": an agreed change is carried out by itself
    cast.run_job("service_changes", "carry_changes")

    with cast.acting(*_DESK) as ctx:
        row = ctx.db.get(ServiceInstance, service)
        assert str(row.address_id) == held.ids["new"], "the service did not move"
        assert "not charged" not in (request(ctx).stands or ""), request(ctx).stands

    def fee_is_paid() -> None:
        """One invoice of 5.00 for the fee, out of the money paid for it."""
        with cast.staff("finance", FINANCE) as ctx:
            fee = charge_state(ctx.db, ctx.tenant_id, fee_key(change))
            assert fee and fee.invoice_id, f"the fee has no invoice: {fee}"
            papers = ctx.db.scalars(
                select(BillingDocument).where(
                    BillingDocument.billing_account_id
                    == UUID(held.ids["account_of_customer"])
                )
            ).all()
            assert len(papers) == 2, "the month's invoice and the fee's"
            (paper,) = (one for one in papers if one.id == fee.invoice_id)
            assert paper.grand_total == Decimal("5.00"), paper.grand_total
            assert balance(ctx, held.ids["account:customer_credit"]) == 0
            assert balance(ctx, held.ids["account:receivable"]) == 0

    fee_is_paid()
    cast.run_job("service_changes", "carry_changes")
    run_charges(cast)
    fee_is_paid()  # the runs again ask nothing more
    cast.run_job("services", "run_services")
    run(cast, far)
    assert on(far.logins(name)[-1]), "the move left the customer switched off"

    # the device left at the old house is asked back and fetched
    with cast.acting(*_OPERATOR) as ctx:
        device = ctx.db.get(Ont, UUID(held.ids["device"]))
        assert device.serial_number == serial and device.due_back_since is not None
    with cast.acting(*_PLANNER) as ctx:
        held.ids["collection"] = str(
            ctx.db.scalars(
                select(WorkOrder.id).where(
                    WorkOrder.service_id == service,
                    WorkOrder.change_request_id.is_(None),
                )
            ).one()
        )
    _does_the_visit(cast, held, f"{key}:collect", "collection", "taken_along")
    with cast.acting(*_OPERATOR) as ctx:
        carry_out(
            ctx,
            Ont,
            "receive_back",
            UUID(held.ids["device"]),
            key=f"{key}:receive-back",
        )
    with cast.acting(*_OPERATOR) as ctx:
        device = ctx.db.get(Ont, UUID(held.ids["device"]))
        assert device.due_back_since is None, "still asked back though it is here"

    raise Missing(
        "a move of house, not fully played:\n"
        + "\n".join(
            (
                gap("subscriptions", "days without service: after the push (ruled)"),
                gap(
                    "service changes",
                    "coverage at the new address: waits for a join (d943)",
                ),
            )
        )
    )
