"""On a running visit the technician adds the customer's identity paper on its
page, opens it, and sends it; the copy taken is in the trail, and after the
visit nothing stands open. The same person is then added as another customer's
contact, the super administrator merges the visited customer into them, and the
paper goes with the one kept. The storage is a folder of the walk.

Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

import pytest
from dotmac_customers.contracts import CustomerCategory
from dotmac_customers.lists import LIST_SPEC
from dotmac_customers.models import CustomerContact
from dotmac_customers.pages import CONTACTS
from dotmac_files import LocalDiskStorageProvider, cleanup, web
from dotmac_files.access import DOWNLOADED_ACTION
from dotmac_files.links import list_file_links
from dotmac_kernel.audit import AuditEvent
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.list_action import run_action
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.commands import planted
from dotmac_kernel.testing.kind_conformance import World
from dotmac_party import lists as party_lists
from dotmac_party.identity_captures import IdentityCapture
from dotmac_staff_workspace.access.users_list import USERS_LIST
from dotmac_work_orders.identity_paper_link import KEEP_DAYS, ON
from dotmac_work_orders.models import WorkOrder
from sqlalchemy import select

from tests.file_use_support import PNG
from tests.scenarios.access import next_code, own_second_step
from tests.scenarios.journey import Held, _press, carry_out, make
from tests.scenarios.name_check import app_key
from tests.scenarios.people import Cast, seen, sees
from tests.scenarios.portal_person import attach, open_file
from tests.scenarios.roles import DISPATCH, FRONT
from tests.scenarios.selling import new_customer
from tests.scenarios.teams import technician_in_a_team


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J16")
@pytest.mark.usefixtures(app_key.__name__)
def test_a_technician_sends_an_identity_paper(cast: Cast, tmp_path: Path) -> None:
    held = Held()
    key = f"walk:{held.run}"
    technician = technician_in_a_team(cast, held, key)
    with cast.staff("setup", frozenset()) as ctx:
        upsert_by_key(ctx.db, ON.domain, ON.key, True, tenant_id=ctx.tenant_id)
        upsert_by_key(
            ctx.db, KEEP_DAYS.domain, KEEP_DAYS.key, 30, tenant_id=ctx.tenant_id
        )
    with cast.staff("desk", FRONT) as ctx:
        party = new_customer(ctx, "Walk", f"Visited {held.run[:8]}").account.party_id
    with cast.staff("dispatch", DISPATCH) as ctx:
        make(
            ctx,
            held,
            f"{key}:visit",
            "visit",
            "visit",
            given={"customer_id": str(party), "warehouse_id": ""},
        )
    visit = UUID(held.ids["visit"])
    start = datetime.now(UTC)
    with cast.staff("dispatch", DISPATCH) as ctx:
        carry_out(
            ctx,
            WorkOrder,
            "plan",
            visit,
            key=f"{key}:plan",
            values={
                "installer": str(technician),
                "scheduled_start": start.isoformat(),
                "scheduled_end": (start + timedelta(hours=2)).isoformat(),
            },
        )
    with cast.outside("installer", technician) as ctx:
        carry_out(ctx, WorkOrder, "start", visit, key=f"{key}:start")
    with cast.staff("desk", FRONT) as ctx:
        asked = ctx.db.scalars(
            select(IdentityCapture.id).where(
                IdentityCapture.tenant_id == ctx.tenant_id,
                IdentityCapture.visit_id == visit,
            )
        ).one()
    folder = LocalDiskStorageProvider(tmp_path)
    with planted(cleanup, "_PROVIDERS", {folder.code: folder}):
        with cast.outside("installer", technician) as ctx:
            sees(ctx, "identity_capture", asked)
            made = attach(ctx, "identity_capture", asked, PNG)
            assert made.status_code == 303, bytes(made.body).decode()
        with cast.outside("installer", technician) as ctx:
            file_id = list_file_links(
                ctx.db,
                scope=TenantScope(ctx.tenant_id),
                record_type="party.identity_capture",
                record_id=asked,
            )[0].file_id
            opened = open_file(ctx, "identity_capture", asked, file_id)
            assert opened.status_code == 200, "their own paper does not open"
    with cast.staff("desk", FRONT) as ctx:
        taken = ctx.db.scalars(
            select(AuditEvent.actor_id).where(
                AuditEvent.tenant_id == ctx.tenant_id,
                AuditEvent.action == DOWNLOADED_ACTION,
                AuditEvent.entity_id == str(file_id),
            )
        ).all()
        assert taken == [str(technician)], "who opened it is not in the trail"
    with cast.outside("installer", technician) as ctx:
        carry_out(
            ctx,
            IdentityCapture,
            "send",
            asked,
            key=f"{key}:send",
            values={"born_said": "", "agreed_how": "Signed on the job sheet"},
        )
    with cast.outside("installer", technician) as ctx:
        found = ctx.db.get(IdentityCapture, asked)
        assert found.progress == "sent"
    with cast.outside("installer", technician) as ctx:
        carry_out(ctx, WorkOrder, "complete", visit, key=f"{key}:done", values={})
    # the visit is over: the paper is the office's, and gone from the technician
    with cast.staff("desk", FRONT) as ctx:
        assert ctx.db.get(IdentityCapture, asked).progress == "filed"
    with cast.outside("installer", technician) as ctx:
        held_by_them = seen(ctx, "identity_capture", asked)
        assert held_by_them is None, "the technician still sees the paper"

    # the office: nobody opens the paper until an administrator gives one person
    # the right, on their page of Users and access
    office = cast.hired("office", "agent")

    def office_opens() -> int:
        with cast.acting("office", "agent") as ctx:
            return web.files_download(
                "party.identity_capture",
                asked,
                file_id,
                db=ctx.db,
                tenant=ctx.db.get(Tenant, ctx.tenant_id),
                party=ctx.db.get(Party, office),
            ).status_code

    with planted(cleanup, "_PROVIDERS", {folder.code: folder}):
        assert office_opens() == 404, "opened without the right"
        # giving a right asks the presser's own code
        secret = own_second_step(cast, "administrator", "admin")
        with cast.acting("administrator", "admin") as ctx:
            version = USERS_LIST.version
            run_action(
                ctx,
                USERS_LIST,
                "give_role",
                str(office),
                {
                    "role": "code:party.identity_capture.show",
                    "reason": "Checks the papers technicians send",
                },
                version.read(ctx, str(office)) if version else None,
                key=f"{key}:give",
                own_code=next_code(secret, ctx),
            )
        assert office_opens() == 200, "the person given the right can't open it"
    with cast.staff("desk", FRONT) as ctx:
        opened_by = ctx.db.scalars(
            select(AuditEvent.actor_id).where(
                AuditEvent.tenant_id == ctx.tenant_id,
                AuditEvent.action == DOWNLOADED_ACTION,
                AuditEvent.entity_id == str(file_id),
            )
        ).all()
        assert str(office) in opened_by, "the office's opening is not in the trail"
    # the same person is also another customer's contact: what was taken goes
    # with the one that stays
    with cast.acting("agent", "agent") as ctx:
        account = run_action(
            ctx,
            LIST_SPEC,
            "create",
            "",
            {
                "kind": "person",
                "category": next(iter(CustomerCategory)).value,
                "first_name": "Walk",
                "last_name": f"Other {held.run[:8]}",
                "confirmed_new": "true",
            },
            None,
            key=f"{key}:other",
        ).record_id
    with cast.acting("agent", "agent") as ctx:
        contact = run_action(
            ctx,
            CONTACTS.declared.spec,
            "create",
            "",
            {
                "customer": str(account),
                "first_name": "Walk",
                "last_name": f"Visited {held.run[:8]}",
                "email": f"visited-{held.run[:8]}@example.com",
                "confirmed_new": "true",
            },
            None,
            key=f"{key}:contact",
        ).record_id
    # the page of contacts names a contact; the merge names the person
    with cast.acting("agent", "agent") as ctx:
        kept = ctx.db.get(CustomerContact, UUID(str(contact))).party_id
    assert kept != party
    # merging takes the right of every record that goes along, which only the
    # super administrator holds in the pack (D-1528, with access)
    with cast.acting("first administrator", "staff") as ctx:
        doubles = party_lists.DOUBLES.declared.spec
        version = doubles.version
        # the merge shows what it moves first, and is confirmed with its seal
        _press(
            ctx,
            doubles,
            "merge",
            str(party),
            {"keep": str(kept), "why": "Kept twice"},
            version.read(ctx, str(party)) if version else None,
            key=f"{key}:merge",
        )
    with cast.staff("desk", FRONT) as ctx:
        assert ctx.db.get(IdentityCapture, asked).party_id == kept
