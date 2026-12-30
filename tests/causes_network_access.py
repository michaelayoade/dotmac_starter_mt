"""The causes of a login's steps: its service ended, its customer came back."""

from __future__ import annotations

import uuid

from dotmac_kernel.lists import ListContext
from dotmac_kernel.testing.kind_conformance import World
from dotmac_network_access import logins

from tests.causes_kit import Recipe


def _retired(ctx: ListContext) -> tuple[str, str]:
    """A service's login, and the service ends."""
    service = f"kit-{uuid.uuid4().hex}"
    made = logins.create_login(
        ctx.db,
        tenant_id=ctx.tenant_id,
        service_ref=service,
        username=f"kit-{uuid.uuid4().hex[:12]}",
        login_id=uuid.uuid4(),
    )
    logins.retire(ctx.db, tenant_id=ctx.tenant_id, service_ref=service)
    return service, str(made.id)


def _service_ended(world: World) -> str:
    with world.context(world.organisation, frozenset()) as ctx:
        return _retired(ctx)[1]


def _service_returned(world: World) -> str:
    with world.context(world.organisation, frozenset()) as ctx:
        former, made = _retired(ctx)
        logins.revive(
            ctx.db,
            tenant_id=ctx.tenant_id,
            service_ref=f"kit-{uuid.uuid4().hex}",
            former_refs=[former],
        )
        return made


RECIPES: tuple[Recipe, ...] = (
    ("access_login", "off", "service_ended", _service_ended),
    ("access_login", "on", "service_returned", _service_returned),
)
