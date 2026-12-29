"""An administrator changes a setting on its page: saved with a reason, the new
value answers from the company. Without a reason, with a value of the wrong
kind, on a page opened before somebody else's change, or by somebody without the
right, nothing changes. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID

import pytest
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.settings_pages import field_token
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.testing.kind_conformance import World
from dotmac_settings_admin import workspace
from dotmac_settings_admin.access import Access
from dotmac_settings_admin.router import may_approve
from dotmac_settings_admin.service import Actor
from dotmac_staff_workspace.access.people import KEY_LONGEST_DAYS as SPEC

from app.example.main import app as web
from tests.scenarios.people import Cast

ADMIN = ("administrator", "admin")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E78", "J71")
def test_a_setting_is_changed(cast: Cast) -> None:
    registry = web.state.settings_page_registry
    area = str(SPEC.domain)
    page = registry.page_of(area, SPEC.key)
    box = f"v_{field_token(area, SPEC.key)}"

    def value() -> object:
        with cast.acting(*ADMIN) as ctx:
            return resolve(ctx.db, SPEC, tenant_id=ctx.tenant_id)

    def opened() -> str:
        with cast.acting(*ADMIN) as ctx:
            return str(workspace.version_of(ctx.db, ctx.tenant_id, page))

    def save(who: tuple[str, str], version: str, said: str, why: str) -> object:
        with cast.acting(*who) as ctx:
            tenant = ctx.db.get(Tenant, ctx.tenant_id)
            party = ctx.db.get(Party, UUID(ctx.actor_id))
            workspace.bind(registry)
            words = workspace.Words(
                getattr(web.state, "wording_registry", None), ctx.db, ctx.tenant_id
            )
            return workspace.save_page(
                ctx.db,
                tenant,
                party,
                registry,
                page,
                words,
                {"version": version, "reason": why, box: said},
                Actor(party_id=party.id, access=Access(registry, ctx.can)),
                may_approve(ctx.db, tenant, party),
            )

    before, seen = value(), opened()
    assert save(ADMIN, seen, "200", "").reason_missing
    assert save(ADMIN, seen, "soon", "Walk").errors
    refused = save(("desk", "agent"), seen, "200", "Walk")
    assert refused.refused and not refused.saved
    assert value() == before, "a refused save changed the value"

    assert save(ADMIN, seen, "200", "Keys may not last so long").saved
    assert value() == 200
    assert save(ADMIN, seen, "300", "From the old page").stale
    assert value() == 200
