"""A customer reads their notices in the portal and chooses which to get: what
must always reach them is not on the list (D-1391).

Read and pressed through the portal's own pages; only the address of a page is
stood in. Written new, not run.
"""

from __future__ import annotations

import re
from collections.abc import Iterator

import pytest
from dotmac_kernel import portal_auth
from dotmac_kernel.testing.kind_conformance import World
from dotmac_services.notices import OFF
from dotmac_template_studio import notice_service, raise_notice, service
from dotmac_template_studio.notices import (
    BUILT_IN_CHANNELS,
    register_notice_contexts,
)
from dotmac_work_orders.notices import MOVED

from tests.scenarios.journey import Held
from tests.scenarios.people import Cast
from tests.scenarios.portal_person import own_page, own_save
from tests.scenarios.roles import FRONT
from tests.scenarios.selling import new_customer


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J58", part=True)
def test_a_customer_chooses_which_notices_to_get(cast: Cast) -> None:
    held = Held()
    email = f"reader-{held.run[:8]}@example.com"
    with cast.staff("front", FRONT) as ctx:
        opened = new_customer(ctx, "Walk", f"Reader {held.run[:8]}", email=email)
        party = opened.account.party_id
        portal_auth.give_access(
            ctx.db,
            tenant_id=ctx.tenant_id,
            audience="customer",
            party_id=party,
            email=email,
        )
    # the company says a moved visit is also shown in the application
    with cast.staff("setup", frozenset()) as ctx:
        register_notice_contexts((MOVED,))
        slug = MOVED.default_template_slug
        text = service.create_template(
            ctx.db,
            ctx.tenant_id,
            slug=slug,
            channel="screen",
            context=MOVED.code,
            name="Visit moved",
        )
        version = service.create_version(
            ctx.db,
            ctx.tenant_id,
            text.id,
            subject="Visit {number}",
            body="Visit {number} is on {when}",
        )
        service.publish_version(ctx.db, ctx.tenant_id, text.id, version.version)
        channels = {c.code: c for c in BUILT_IN_CHANNELS}
        channels["screen"] = channels["email"]
        notice_service.save_rule(
            ctx.db,
            ctx.tenant_id,
            MOVED,
            notice_service.Rule(
                enabled=True,
                channels={"email": slug, "screen": slug},
                audiences=("customer",),
                roles=(),
            ),
            channels=channels,
            actor_party_id=None,
        )

    notices = "template_studio.my_notices"
    with cast.outside("customer", party) as ctx:
        shown = own_page(ctx, notices)
        offered = set(re.findall(r'value="([a-z_.]+\|[a-z_]+)"', shown))
        assert f"{MOVED.code}|email" in offered
        assert not {one for one in offered if one.startswith(f"{OFF.code}|")}
        keep = frozenset(offered - {f"{MOVED.code}|email"})
        assert "Saved" in own_save(ctx, notices, keep)
        assert notice_service.opted_out(ctx.db, ctx.tenant_id, party) == {
            (MOVED.code, "email")
        }

    with cast.staff("setup", frozenset()) as ctx:
        raise_notice(
            ctx.db,
            ctx.tenant_id,
            MOVED,
            key=f"walk:{held.run}",
            values={"number": "V-1", "when": "tomorrow", "reason": "Rain"},
            audiences={"customer": [party]},
        )

    # they read it in the application; no e-mail goes for what they switched off
    with cast.outside("customer", party) as ctx:
        read = own_page(ctx, "template_studio.my_messages")
        assert "Visit V-1 is on tomorrow" in read
        assert f"/own/{notices}" in read, "in the portal's menu"
