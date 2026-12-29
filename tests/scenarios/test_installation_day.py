"""Installation day: the contractor reads the job on their page, photographs the
work, records the numbered device they fitted and finishes; the planner accepts
it. Written new, not run.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

import pytest
from dotmac_customers.models import CustomerAccount
from dotmac_files import LocalDiskStorageProvider, cleanup
from dotmac_files.links import list_file_links
from dotmac_inventory.models import Item
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.testing.commands import planted
from dotmac_work_orders.models import VisitMaterial, WorkOrder
from sqlalchemy import select

from tests.file_use_support import PNG
from tests.scenarios.invoiced import invoiced
from tests.scenarios.journey import Held, act, carry_out, make
from tests.scenarios.people import Cast
from tests.scenarios.portal_person import attach
from tests.scenarios.test_contractor_day import _visit
from tests.scenarios.test_equipment_lent_and_charged import (
    PLANNER,
    _stock,
    cast,  # noqa: F401
)


@pytest.mark.journey("J49")
def test_a_contractor_installs(cast: Cast, tmp_path: Path) -> None:  # noqa: F811
    held = Held()
    key = f"walk:{held.run}"
    fitted, spare = f"EQ-{held.run[:8]}".upper(), f"KEPT-{held.run[:8]}".upper()
    invoiced(cast, held, key, "prepaid", charged=False)
    _stock(cast, held, key, fitted, spare)
    contractor = cast.contractor("contractor")

    with cast.acting(*PLANNER) as ctx:
        party = ctx.db.get(CustomerAccount, UUID(held.ids["customer"])).party_id
        sku = ctx.db.get(Item, UUID(held.ids["item"])).sku
        make(
            ctx,
            held,
            f"{key}:visit",
            "visit",
            "visit",
            given={
                "work_type": "installation",
                "title": "Fit the made-up router",
                "customer_id": str(party),
                "warehouse_id": held.ids["warehouse"],
            },
        )
        when = {
            "installer": str(contractor),
            "set_scheduled_start": datetime.now(UTC).isoformat(),
            "set_scheduled_end": (datetime.now(UTC) + timedelta(hours=2)).isoformat(),
        }
        act(ctx, held, f"{key}:plan", "visit", "visit", "plan", values=when)
    visit = UUID(held.ids["visit"])

    def press(step: str, **values: str) -> None:
        with cast.outside("installer", contractor) as ctx:
            carry_out(ctx, WorkOrder, step, visit, key=f"{key}:{step}", values=values)

    # the job, as their own page reads it
    with cast.outside("installer", contractor) as ctx:
        job = _visit(ctx, held.ids["visit"])
        assert job is not None, "the installation is not theirs to read"
    for step in ("accept", "en_route", "arrived", "start"):
        press(step)
    folder = LocalDiskStorageProvider(tmp_path)
    with (
        planted(cleanup, "_PROVIDERS", {folder.code: folder}),
        cast.outside("installer", contractor) as ctx,
    ):
        made = attach(ctx, "visit", visit, PNG)
        assert made.status_code == 303, bytes(made.body).decode()
    press("use_material", item_code=sku, quantity="1", serial_numbers=fitted)
    press("sign_off", signer="Made-up Customer", agrees="true")
    press("complete")

    with cast.acting(*PLANNER) as ctx:
        act(ctx, held, f"{key}:approve", "visit", "visit", "approve")
    with cast.acting(*PLANNER) as ctx:
        assert list_file_links(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            record_type="work_orders.visit",
            record_id=visit,
        ), "the photo is not on the visit"
        lines = ctx.db.scalars(
            select(VisitMaterial).where(VisitMaterial.work_order_id == visit)
        ).all()
        assert [line.serial_numbers for line in lines] == [fitted], (
            "the numbered device is not kept"
        )
