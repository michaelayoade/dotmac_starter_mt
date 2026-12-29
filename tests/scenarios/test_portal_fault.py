"""A customer's fault: they see it in their portal and staff take it to closed.

They report it on the portal and send a file with an answer; the company's
switch for faults from the portal is turned on here. The files are kept in a
folder of the walk. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from uuid import UUID

import pytest
from dotmac_files import LocalDiskStorageProvider, cleanup
from dotmac_kernel.doctype_resource import create_own
from dotmac_kernel.testing.commands import planted
from dotmac_kernel.testing.kind_conformance import World
from dotmac_ticketing.models import TenantTicket

from tests.scenarios.journey import Held, carry_out, kind
from tests.scenarios.moments import switch_on
from tests.scenarios.people import Cast, sees
from tests.scenarios.portal_person import answer_with_file
from tests.scenarios.roles import FRONT, SUPPORT
from tests.scenarios.selling import new_customer


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J1")
def test_a_customers_fault(cast: Cast, tmp_path: Path) -> None:
    held = Held()
    key = f"walk:{held.run}"
    with cast.staff("front", FRONT) as ctx:
        opened = new_customer(
            ctx,
            "Walk",
            f"Faulted {held.run[:8]}",
            email=f"faulted-{held.run[:8]}@example.com",
        )
        held.ids["customer"], party = str(opened.account.id), opened.account.party_id
    with cast.staff("support lead", SUPPORT) as ctx:
        switch_on(ctx, portal_reports=True)
    with cast.outside("customer", party) as ctx:
        fault = create_own(
            ctx,
            kind("ticket"),
            {
                "title": "No service since this morning",
                "customer_text": "The line is down",
            },
            f"{key}:report",
        )
        held.ids["fault"] = str(fault)
    with cast.outside("customer", party) as ctx:
        sees(ctx, "ticket", held.ids["fault"])
    folder = LocalDiskStorageProvider(tmp_path)
    with (
        planted(cleanup, "application_storage", lambda: folder),
        cast.outside("customer", party) as ctx,
    ):
        said = answer_with_file(
            ctx,
            kind("ticket").code,
            UUID(held.ids["fault"]),
            "Here is what the box shows",
            b"%PDF-1.4\n% the box\nstartxref\n0\n%%EOF\n",
        )
        assert said.status_code == 303, bytes(said.body).decode()
    for action, values in (
        ("take", {}),
        ("comment", {"body": "We are on it", "tell": ""}),
        ("resolve", {}),
        ("close", {}),
    ):
        with cast.staff("agent", SUPPORT) as ctx:
            carry_out(
                ctx,
                TenantTicket,
                action,
                UUID(held.ids["fault"]),
                key=f"{key}:{action}",
                values=values,
            )
    with cast.outside("customer", party) as ctx:
        sees(ctx, "ticket", held.ids["fault"])
        row = ctx.db.get(TenantTicket, UUID(held.ids["fault"]))
        assert row.status == "closed", "the fault is left open"
