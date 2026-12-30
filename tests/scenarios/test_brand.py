"""An administrator sets the company's name and it is what the apps show.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from types import SimpleNamespace
from uuid import UUID

import pytest
from dotmac_brand_profiles.service import (
    ProfileFields,
    UpsertTenantProfileCommand,
    resolve_for_tenant,
    upsert_tenant_profile,
)
from dotmac_brand_profiles.versions import VERSIONED, binding_of
from dotmac_brand_profiles.versions import _store as VERSIONS_STORE
from dotmac_kernel.testing.kind_conformance import World

from app.example.main import app
from tests.file_use_support import PNG
from tests.scenarios.journey import Held, Missing, gap
from tests.scenarios.people import Cast


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J74")
def test_the_company_name_is_set(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    rights = frozenset({"brand_profiles.manage"})
    with cast.staff("administrator", rights) as ctx:
        upsert_tenant_profile(
            ctx.db,
            UpsertTenantProfileCommand(
                command_id=f"{key}:brand",
                tenant_id=ctx.tenant_id,
                scope_type="tenant",
                profile_code=f"walk-{held.run[:8]}",
                fields=ProfileFields(display_name="Made-up Company"),
                saved_by=ctx.actor_id,
                activate_on_create=True,
            ),
        )
    with cast.staff("administrator", rights) as ctx:
        shown = resolve_for_tenant(
            ctx.db, tenant_id=ctx.tenant_id, chain=(("tenant", None),)
        )
        assert shown.get("display_name") == "Made-up Company"


@pytest.mark.journey("J74")
def test_the_brand_is_drafted_published_and_put_back(cast: Cast) -> None:
    """The branding page's own steps: save a draft, put it in force, then go
    back to the earlier version."""
    with cast.acting("clerk", "staff") as ctx:
        assert not ctx.can(VERSIONED.publish), "a clerk may change the company's face"

    def shown(ctx) -> tuple[str, str]:  # type: ignore[no-untyped-def]
        said = resolve_for_tenant(
            ctx.db, tenant_id=ctx.tenant_id, chain=(("tenant", None),)
        )
        return str(said.get("display_name")), str(said.get("primary_color"))

    def publish(name: str, colour: str, reason: str) -> None:
        with cast.acting("administrator", "admin") as ctx:
            me = UUID(ctx.actor_id)
            number, _ = VERSIONED.save(
                ctx.db,
                ctx.tenant_id,
                ctx.tenant_id,
                None,
                {"display_name": name, "primary_hex": colour, "reason": reason},
                me,
            )
            assert shown(ctx)[0] != name, "a draft is already in force"
            VERSIONED.publish_it(ctx.db, ctx.tenant_id, ctx.tenant_id, number, me)

    publish("First Company", "#113355", "Starting")
    with cast.acting("administrator", "admin") as ctx:
        first = max(
            v.number for v in VERSIONED.versions(ctx.db, ctx.tenant_id, ctx.tenant_id)
        )
    publish("Second Company", "#553311", "Renamed")
    with cast.acting("administrator", "admin") as ctx:
        assert shown(ctx) == ("Second Company", "#553311")
        VERSIONED.go_back(
            ctx.db, ctx.tenant_id, ctx.tenant_id, first, UUID(ctx.actor_id)
        )
    with cast.acting("administrator", "admin") as ctx:
        assert shown(ctx) == ("First Company", "#113355"), "not put back"


@pytest.mark.journey("J74")
def test_a_logo_is_uploaded_and_put_in_force(cast: Cast) -> None:
    """The branding page's own upload: the picture is checked and kept, the
    draft that names it is published, and its bytes are read back."""
    request = SimpleNamespace(app=app)
    with cast.acting("administrator", "admin") as ctx:
        me = UUID(ctx.actor_id)
        ref = VERSIONS_STORE(
            request, ctx.db, ctx.tenant_id, "logo.png", "image/png", PNG
        )
        number, _ = VERSIONED.save(
            ctx.db,
            ctx.tenant_id,
            ctx.tenant_id,
            None,
            {
                "display_name": "Made-up Company",
                "logo_file_ref": ref,
                "reason": "A logo",
            },
            me,
        )
        VERSIONED.publish_it(ctx.db, ctx.tenant_id, ctx.tenant_id, number, me)
    with cast.acting("administrator", "admin") as ctx:
        binding = binding_of(request)
        scope = binding.scope_for(ctx.tenant_id)
        said = resolve_for_tenant(
            ctx.db, tenant_id=ctx.tenant_id, chain=(("tenant", None),)
        )
        assert str(said.get("logo_file_ref")) == ref
        target = binding.files.read_target(ctx.db, scope=scope, file_ref=ref)
        assert binding.files.read_checked(scope=scope, target=target).content == PNG
    raise Missing(
        "branding, not fully played:\n"
        + gap("brand profiles", "no login pictures and no app manifest exist")
    )
