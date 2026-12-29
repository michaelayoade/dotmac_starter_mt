"""The causes of a visit's steps: a sold line, its order's money, a device that
came back and an installer who is gone."""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from uuid import UUID

from dotmac_kernel.lists import ListContext
from dotmac_kernel.testing import samples
from dotmac_kernel.testing.kind_conformance import World, arranged, rights_of_kind
from dotmac_work_orders import field, records, sold
from dotmac_work_orders.models import WorkOrder
from dotmac_work_orders.settings import CUSTOMERS_CHOOSE, SOLD_ITEMS_NEEDING_A_VISIT
from sqlalchemy import select

from tests.causes_kit import Recipe, a_person, setting


def _sold_visit(ctx: ListContext) -> tuple[UUID, str]:
    """A customer who chooses the time buys a line that needs a visit."""
    line, item = uuid.uuid4(), f"kit-{uuid.uuid4().hex[:8]}"
    said = {
        "line_id": str(line),
        "order_id": str(uuid.uuid4()),
        "catalogue_ref": item,
        "customer_id": str(a_person(ctx)),
        "description": "Kit",
    }
    with (
        setting(ctx, SOLD_ITEMS_NEEDING_A_VISIT, item),
        setting(ctx, CUSTOMERS_CHOOSE, True),
    ):
        sold.line_sold(SimpleNamespace(tenant_id=ctx.tenant_id, payload=said), ctx.db)
    made = ctx.db.scalar(select(WorkOrder.id).where(WorkOrder.order_line_id == line))
    assert made is not None, "the sold line drafted no visit"
    return line, str(made)


def _line_sold(world: World) -> str:
    with world.context(world.organisation, frozenset()) as ctx:
        return _sold_visit(ctx)[1]


def _order_held(world: World) -> str:
    with world.context(world.organisation, frozenset()) as ctx:
        line, made = _sold_visit(ctx)
        sold.SoldLines().hold(ctx.db, ctx.tenant_id, line)
        return made


def _order_paid(world: World) -> str:
    with world.context(world.organisation, frozenset()) as ctx:
        line, made = _sold_visit(ctx)
        sold.SoldLines().hold(ctx.db, ctx.tenant_id, line)
        sold.SoldLines().release(ctx.db, ctx.tenant_id, line)
        return made


def _device_back(world: World) -> str:
    service, device = uuid.uuid4(), f"KIT-{uuid.uuid4().hex[:8]}"
    with world.context(world.organisation, frozenset()) as ctx:
        records.draft_collection(
            ctx.db,
            tenant_id=ctx.tenant_id,
            service_id=service,
            device_ref=device,
            address="Kit",
        )
        made = ctx.db.scalar(
            select(WorkOrder.id).where(WorkOrder.service_id == service)
        )
        records.drop_collections(ctx.db, tenant_id=ctx.tenant_id, device_ref=device)
        return str(made)


def _installer_gone(world: World) -> str:
    """One sent out, whose installer can't take it any more."""
    item = samples.resource_of_kind("visit")
    assert item is not None
    with world.context(world.organisation, rights_of_kind(item)) as ctx:
        made = samples.make_record(ctx, item)
        row = ctx.db.get(WorkOrder, UUID(made))
        assert row is not None
        with arranged(WorkOrder):
            row.status, row.installer_id = "dispatched", a_person(ctx)
            ctx.db.flush()
        field.give_back(row)
        ctx.db.flush()
        return made


RECIPES: tuple[Recipe, ...] = (
    ("visit", "offer", "line_sold", _line_sold),
    ("visit", "offer", "order_paid", _order_paid),
    ("visit", "put_on_hold", "order_held", _order_held),
    ("visit", "cancel", "device_back", _device_back),
    ("visit", "back_to_planner", "installer_gone", _installer_gone),
)
