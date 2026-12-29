"""A contractor's day: invited, sees their own visits and no other, puts the day in
their order, adds a photo and records material on the running visit, reads the
customer's phone only around the planned day and until the visit is closed, and
sees nothing once Purchasing has ended the contract. The storage is a folder of
the walk. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from dotmac_files import LocalDiskStorageProvider, cleanup
from dotmac_files.links import list_file_links
from dotmac_inventory.models import Item
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import installed_datasets
from dotmac_kernel.datasets import DatasetQuery, Use, Viewer
from dotmac_kernel.lists import ListContext
from dotmac_kernel.testing.commands import planted
from dotmac_kernel.testing.kind_conformance import World
from dotmac_procurement.models import SupplierContract
from dotmac_work_orders.models import VisitMaterial, WorkOrder
from sqlalchemy import select

from tests.file_use_support import PNG
from tests.scenarios.contractor_sign_in import contractor_signed_in, lets_in
from tests.scenarios.journey import Held, carry_out, make
from tests.scenarios.people import Cast
from tests.scenarios.portal_link import (
    app_address,
)
from tests.scenarios.portal_person import attach
from tests.scenarios.running import paying_customer
from tests.scenarios.selling import party_of
from tests.scenarios.test_equipment_is_installed import _receive, stock_setup_hired

PHONE = "0800 000 0000"
__all__ = ["app_address"]


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _visit(ctx: ListContext, record_id: str) -> Mapping[str, Any] | None:
    """The visit as the person signed in reads it, its phone asked for."""
    data = next(d for d in installed_datasets() if d.code == "work_orders.visit")
    viewer = Viewer(UUID(ctx.actor_id), ctx.can, ctx.audience, db=ctx.db)
    query = DatasetQuery(
        viewer,
        (data.key, "contact_phone"),
        {},
        None,
        2,
        ids=(record_id,),
        road=Use.LIST,
    )
    page = data.reader.page(ctx.db, TenantScope(ctx.tenant_id), query)
    return next(iter(page.rows), None)


@pytest.mark.journey("J47")
def test_a_contractors_day(
    cast: Cast, database: dict[str, str], tmp_path: Path, app_address: None
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    paying_customer(cast, held, key)
    stock_setup_hired(cast, held, f"{key}:stock")
    with cast.acting("store", "stores") as ctx:
        _receive(ctx, held, f"{key}:receive")
        sku = ctx.db.get(Item, UUID(held.ids["item"])).sku
    colleague = cast.contractor("another contractor")
    contractor = contractor_signed_in(cast, database, held, key)

    now = datetime.now(UTC)
    for name, installer, start in (
        ("today", contractor, now + timedelta(hours=1)),
        ("later", contractor, now + timedelta(days=10)),
        ("theirs", colleague, now + timedelta(hours=2)),
        ("afternoon", contractor, now + timedelta(hours=1, minutes=1)),
    ):
        with cast.acting("planner", "planner") as ctx:
            make(
                ctx,
                held,
                f"{key}:{name}",
                name,
                "visit",
                given={
                    "public_id": f"V-{held.run[:6]}-{name}",
                    "title": f"Repair, {name}",
                    "customer_id": party_of(ctx, held.ids["customer"]),
                    "warehouse_id": held.ids["warehouse"],
                    "contact_phone": PHONE,
                },
            )
        with cast.acting("planner", "planner") as ctx:
            carry_out(
                ctx,
                WorkOrder,
                "plan",
                UUID(held.ids[name]),
                key=f"{key}:{name}:plan",
                values={
                    "installer": str(installer),
                    "scheduled_start": start.isoformat(),
                    "scheduled_end": (start + timedelta(hours=1)).isoformat(),
                },
            )

    with cast.outside("installer", contractor) as ctx:
        near, far = _visit(ctx, held.ids["today"]), _visit(ctx, held.ids["later"])
        assert near and near["contact_phone"], "no phone on the day"
        assert far is not None, "a later visit of theirs is not listed"
        assert not far["contact_phone"], "the phone is read days ahead"
        assert _visit(ctx, held.ids["theirs"]) is None, "sees another's visit"
    with cast.outside("installer", contractor) as ctx:
        carry_out(
            ctx,
            WorkOrder,
            "do_earlier",
            UUID(held.ids["afternoon"]),
            key=f"{key}:earlier",
        )
    with cast.outside("installer", contractor) as ctx:
        first, second = (
            ctx.db.get(WorkOrder, UUID(held.ids[name]), populate_existing=True)
            for name in ("afternoon", "today")
        )
        assert first.day_order < second.day_order, "the day's order did not change"
    today = UUID(held.ids["today"])

    def press(step: str, **values: str) -> None:
        with cast.outside("installer", contractor) as ctx:
            carry_out(
                ctx,
                WorkOrder,
                step,
                today,
                key=f"{key}:today:{step}",
                values=values,
            )

    for step in ("accept", "en_route", "arrived", "start"):
        press(step)
    folder = LocalDiskStorageProvider(tmp_path)
    with (
        planted(cleanup, "_PROVIDERS", {folder.code: folder}),
        cast.outside("installer", contractor) as ctx,
    ):
        made = attach(ctx, "visit", today, PNG)
        assert made.status_code == 303, bytes(made.body).decode()
    press("use_material", item_code=sku, quantity="1")
    with cast.outside("installer", contractor) as ctx:
        assert list_file_links(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            record_type="work_orders.visit",
            record_id=today,
        ), "the photo is not on the visit"
        assert ctx.db.scalars(
            select(VisitMaterial).where(VisitMaterial.work_order_id == today)
        ).all(), "the material is not kept"
    press("sign_off", signer="Made-up Customer", agrees="true")
    press("complete")
    with cast.outside("installer", contractor) as ctx:
        closed = _visit(ctx, held.ids["today"])
        assert closed is not None, "their closed visit is gone"
        assert not closed["contact_phone"], "the phone stays after the visit"

    with cast.acting("buyer", "purchasing") as ctx:
        carry_out(
            ctx,
            SupplierContract,
            "end_early",
            UUID(held.ids["contract"]),
            key=f"{key}:end-contract",
            reason="The work is over",
        )
    assert not lets_in(cast, contractor), "let in after the contract ended"
    with cast.outside("installer", contractor) as ctx:
        for name in ("today", "later", "afternoon"):
            assert _visit(ctx, held.ids[name]) is None, f"still sees the {name} visit"
