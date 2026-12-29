"""The change history is downloaded: the file says who resolved the ticket, and
the download itself is written into the history.

Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID, uuid4

import pytest
from dotmac_kernel.list_action import run_action
from dotmac_kernel.models import Party, Role, Tenant
from dotmac_kernel.settings_pages import field_token
from dotmac_kernel.testing.kind_conformance import World
from dotmac_settings_admin import history, workspace
from dotmac_settings_admin.access import Access
from dotmac_settings_admin.router import may_approve
from dotmac_settings_admin.service import Actor
from dotmac_staff_workspace.access import role_rights_list
from dotmac_staff_workspace.access.people import KEY_LONGEST_DAYS as SPEC
from dotmac_ticketing.models import TenantTicket
from sqlalchemy import select

from app.example.main import app as web
from tests.scenarios.journey import Held, carry_out, make
from tests.scenarios.people import Cast
from tests.scenarios.roles import SUPPORT
from tests.scenarios.second_step import own_code


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J81")
@pytest.mark.journey("E80", part=True)
def test_the_history_is_downloaded(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    with cast.staff("agent", SUPPORT) as ctx:
        make(
            ctx,
            held,
            f"{key}:ticket",
            "ticket",
            "ticket",
            given={"title": "Made-up fault", "customer": ""},
        )
    for action in ("take", "resolve"):
        with cast.staff("agent", SUPPORT) as ctx:
            carry_out(
                ctx,
                TenantTicket,
                action,
                UUID(held.ids["ticket"]),
                key=f"{key}:{action}",
            )
    rights = SUPPORT | {history.READ, history.EXPORT}
    query = history._LIST.query_from_params([])
    files = []
    for _ in range(2):
        with cast.staff("lead", rights) as ctx:
            found = history.history_file(
                ctx.db,
                ctx.db.get(Tenant, ctx.tenant_id),
                ctx.db.get(Party, UUID(ctx.actor_id)),
                query,
            )
            files.append(found.body.decode("utf-8-sig"))
    first, second = files
    assert held.ids["ticket"] in first
    # the first download is a line of the second file
    assert len(second.splitlines()) > len(first.splitlines())


@pytest.mark.journey("J81")
@pytest.mark.journey("E80", part=True)
def test_a_changed_setting_and_a_changed_right(cast: Cast) -> None:
    """A setting saved on its page and a right given on the roles' list are both
    in the history, with who did it, on the page and in the file, filtered."""
    registry = web.state.settings_page_registry
    area = str(SPEC.domain)
    page = registry.page_of(area, SPEC.key)
    me = cast.hired("first administrator", "staff")

    with cast.acting("first administrator", "staff") as ctx:
        tenant = ctx.db.get(Tenant, ctx.tenant_id)
        party = ctx.db.get(Party, me)
        workspace.bind(registry)
        saved = workspace.save_page(
            ctx.db,
            tenant,
            party,
            registry,
            page,
            workspace.Words(
                getattr(web.state, "wording_registry", None), ctx.db, ctx.tenant_id
            ),
            {
                "version": str(workspace.version_of(ctx.db, ctx.tenant_id, page)),
                "reason": "Keys may not last so long",
                f"v_{field_token(area, SPEC.key)}": "200",
            },
            Actor(party_id=party.id, access=Access(registry, ctx.can)),
            may_approve(ctx.db, tenant, party),
        )
        assert saved.saved, saved

    code = "audit_history.read"
    theirs = own_code(cast, ("first administrator", "staff"))
    with cast.acting("first administrator", "staff") as ctx:
        role = ctx.db.scalars(
            select(Role).where(Role.tenant_id == ctx.tenant_id, Role.slug == "agent")
        ).one()
        record = f"{role.id}:{code}"
        rights = role_rights_list.LIST_SPEC
        run_action(
            ctx,
            rights,
            "give",
            record,
            {"reason": "Agents answer who changed a ticket"},
            rights.version.read(ctx, record),
            key=f"walk:{uuid4().hex}",
            own_code=theirs,
        )
        role_id = str(role.id)

    for said, about in (("setting", SPEC.key), ("role", role_id)):
        query = history._LIST.query_from_params(
            [("record_type", said), ("record_id", about)]
        )
        with cast.acting("first administrator", "staff") as ctx:
            tenant = ctx.db.get(Tenant, ctx.tenant_id)
            party = ctx.db.get(Party, me)
            rows, total = history.read_page(
                ctx.db,
                ctx.tenant_id,
                query,
                reader=history.history_reader(ctx.db, tenant, party),
            )
            assert total == 1 and len(rows) == 1, (said, total)
            found = history.history_file(ctx.db, tenant, party, query)
            text = found.body.decode("utf-8-sig")
        assert about in text and len(text.strip().splitlines()) == 2, text
