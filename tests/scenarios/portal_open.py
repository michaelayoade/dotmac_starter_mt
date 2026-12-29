"""The customers' portal starts shut: an administrator opens it on its settings
page, by the page's own command. Written new, not run.
"""

from __future__ import annotations

from uuid import UUID

from dotmac_kernel.lists import PORTAL_OPEN
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.settings_pages import field_token
from dotmac_kernel.settings_resolver import SettingSpec, resolve
from dotmac_settings_admin import workspace
from dotmac_settings_admin.access import Access
from dotmac_settings_admin.router import may_approve
from dotmac_settings_admin.service import Actor

from app.example.main import app
from tests.scenarios.people import Cast

_OPENER = ("portal opener", "admin")


def opens_the_customer_portal(cast: Cast) -> None:
    switches(cast, PORTAL_OPEN["customer"], True)


def shuts_the_customer_portal(cast: Cast) -> None:
    switches(cast, PORTAL_OPEN["customer"], False)


def switches(cast: Cast, spec: SettingSpec[bool], on: bool) -> None:
    """A yes/no setting, saved on its own page by an administrator."""
    registry = app.state.settings_page_registry
    page = registry.page_of(str(spec.domain), spec.key)
    box = f"v_{field_token(str(spec.domain), spec.key)}"
    with cast.acting(*_OPENER) as ctx:
        if resolve(ctx.db, spec, tenant_id=ctx.tenant_id) is on:
            return
        tenant = ctx.db.get(Tenant, ctx.tenant_id)
        party = ctx.db.get(Party, UUID(ctx.actor_id))
        workspace.bind(registry)
        words = workspace.Words(
            getattr(app.state, "wording_registry", None), ctx.db, ctx.tenant_id
        )
        saved = workspace.save_page(
            ctx.db,
            tenant,
            party,
            registry,
            page,
            words,
            {
                "version": str(workspace.version_of(ctx.db, ctx.tenant_id, page)),
                "reason": "Said on its page",
                box: "true" if on else "false",
            },
            Actor(party_id=party.id, access=Access(registry, ctx.can)),
            may_approve(ctx.db, tenant, party),
        )
        assert saved.saved, f"{spec.key} was not saved"
