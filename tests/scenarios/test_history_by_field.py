"""A record's own section, the History page's list and one entry say each field
as the record's page has it: a stored value the page doesn't have is "changed".

Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from uuid import UUID

import pytest
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.history_rights import TRAIL_RIGHT, record_trail
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.signed_in import SignedInPerson
from dotmac_kernel.testing.kind_conformance import World
from dotmac_settings_admin import history
from dotmac_ticketing.models import TenantTicket

from tests.scenarios.journey import Held, kind, make
from tests.scenarios.people import Cast
from tests.scenarios.roles import SUPPORT


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def test_a_value_the_page_does_not_have_is_changed(cast: Cast) -> None:
    held = Held()
    with cast.staff("agent", SUPPORT) as ctx:
        make(
            ctx,
            held,
            f"by-field:{held.run}",
            "ticket",
            "ticket",
            given={"title": "Made-up fault", "customer": ""},
        )
    ticket = held.ids["ticket"]
    with cast.staff("lead", SUPPORT | {TRAIL_RIGHT, "audit_history.read"}) as ctx:
        line = write_audit_event(
            ctx.db,
            tenant_id=ctx.tenant_id,
            actor_type="system",
            action="record.changed",
            entity_type=TenantTicket.__table__.fullname,
            entity_id=ticket,
            details={
                "changes": [{"field": "stored_only", "old": "111111", "new": "222222"}]
            },
        )
        ctx.db.flush()
        person = ctx.db.get(Party, UUID(ctx.actor_id))
        tenant = ctx.db.get(Tenant, ctx.tenant_id)
        section = record_trail(
            kind("ticket").code,
            replace(ctx, actor=person),
            ticket,
            limit=20,
            offset=0,
        )
        reader = history.history_reader(ctx.db, tenant, person)
        query = history._LIST.query_from_params([])
        rows, _total = history.read_page(ctx.db, ctx.tenant_id, query, reader=reader)
        found = history.read_record(
            ctx.db, ctx.tenant_id, "audit", line.id.hex, reader=reader
        )
    assert found is not None
    entry, others = found
    said = [
        *(one.text for one in section),
        *(one.changes for one in (*rows, entry, *others)),
    ]
    assert any("stored_only: changed" in one for one in said)
    assert not any("111111" in one or "222222" in one for one in said)


def test_an_application_with_its_own_sign_in_fills_the_section(cast: Cast) -> None:
    held = Held()
    with cast.staff("agent", SUPPORT) as ctx:
        make(
            ctx,
            held,
            f"own-sign-in:{held.run}",
            "ticket",
            "ticket",
            given={"title": "Made-up fault", "customer": ""},
        )
    with cast.staff("lead", SUPPORT | {TRAIL_RIGHT}) as ctx:
        signed = SignedInPerson(
            id=UUID(ctx.actor_id),
            tenant_id=ctx.tenant_id,
            display_name="Made-up person",
            email=None,
            audience="staff",
            permissions=SUPPORT | {TRAIL_RIGHT},
        )
        lines = record_trail(
            kind("ticket").code,
            replace(ctx, actor=signed),
            held.ids["ticket"],
            limit=20,
            offset=0,
        )
    assert lines
