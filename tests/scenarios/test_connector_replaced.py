"""The sign-in server is replaced by another connection: nothing goes to the new
one until a person turns sending on, then the logins go there and only there.
And a connection is paused on its page and turned on again (Meta stood in under
the real connector). Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from dotmac_kernel import settings_crypto as sc
from dotmac_kernel.branding import reset_brand_cache
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World
from dotmac_network_control import settings
from dotmac_services.running import replan

from tests.scenarios.equipment import StandIn, login_for, run, sends_to
from tests.scenarios.journey import Held, later
from tests.scenarios.meta_provider import ADVERTS, graph, meta_connection
from tests.scenarios.people import Cast
from tests.scenarios.roles import NETWORK, SETUP
from tests.scenarios.running import paying_customer
from tests.test_integration_organisation_pg import _activate, _key


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.fixture
def app_key(database: dict[str, str]) -> Iterator[None]:
    """The key the connection's secrets are sealed with, made for this run."""
    key = _key("ak-walk-off-on")
    sc.install_app_keys([key])
    _activate(database["super"], key.key_id)
    yield
    sc.clear_app_keys()


@pytest.fixture
def own_address(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("BRAND_APP_URL", "https://walk.example.org")
    reset_brand_cache()
    yield
    reset_brand_cache()


@pytest.mark.journey("J78")
def test_a_connection_is_switched_off_and_on(
    cast: Cast, app_key: None, own_address: None
) -> None:
    held = Held()
    with meta_connection(
        cast,
        held,
        flow=ADVERTS,
        account=str(int(held.run[:8], 16)),
        answers=graph(),
        again=True,
    ) as read:
        read()


@pytest.mark.journey("J78")
def test_the_connector_is_replaced(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    later(
        "staff chat",
        "a link to a staff chat",
        decided="2026-12-27",
        paper="journeys-sub-missing-20261227.md",
    )
    service = paying_customer(cast, held, key)
    far = StandIn()
    sends_to(cast, held, key, "radius-1")
    cast.run_job("services", "run_services")
    name = login_for(cast, held, key, service)
    run(cast, far)
    assert [c for c, _, _ in far.sent] == ["radius-1"], far.sent

    with cast.staff("setup", SETUP) as ctx:
        upsert_by_key(
            ctx.db,
            settings.NETWORK_DOMAIN,
            settings.LOGIN_CONNECTION.key,
            "radius-2",
            tenant_id=ctx.tenant_id,
        )
    with cast.staff("network", NETWORK) as ctx:
        replan(ctx.db, ctx.tenant_id, service, actor_ref=ctx.actor_id, now=ctx.now)
    run(cast, far)
    assert len(far.sent) == 1, "sent to a connection nobody turned on"

    sends_to(cast, held, f"{key}:again", "radius-2")
    with cast.staff("network", NETWORK) as ctx:
        replan(ctx.db, ctx.tenant_id, service, actor_ref=ctx.actor_id, now=ctx.now)
    run(cast, far)
    afterwards = [c for c, _, body in far.sent[1:] if body.get("username") == name]
    assert afterwards and set(afterwards) == {"radius-2"}, far.sent
