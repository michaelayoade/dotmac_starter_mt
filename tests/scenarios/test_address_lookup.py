"""Staff look a written address up on the map: the switch is on, a connection is
chosen for the map supplier, the button on the address records the question, the
day job asks it, and a person accepts one point and refuses another.

The supplier is stood in for under the real map connector. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal
from uuid import UUID

import httpx
import pytest
from dotmac_connector_map_tiles.geocode import GEOCODE, KEY, GeocodeConnector
from dotmac_customers import points
from dotmac_customers.addresses import AddressValues, add_address
from dotmac_customers.models import CustomerAddress
from dotmac_customers.pages import ADDRESSES
from dotmac_customers.place_changes import CustomerPlaceChange
from dotmac_customers.point_lookup_link import ON
from dotmac_customers.point_lookup_link import module as lookup
from dotmac_integration import (
    ConnectorRegistry,
    NetworkTarget,
    add_binding,
    checks,
    connector_source,
    create_draft,
    enable,
    put_config_revision,
    put_connector_secret,
    set_binding_enabled,
)
from dotmac_kernel import settings_crypto as sc
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.list_action import run_action
from dotmac_kernel.testing.commands import tenant_session
from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import select

from tests.scenarios.journey import Held, carry_out
from tests.scenarios.people import Cast
from tests.scenarios.roles import PLACES
from tests.scenarios.selling import an_area, new_customer
from tests.test_integration_organisation_pg import _activate, _key

#: What the made-up supplier answers, one after the other.
_POINTS = ((3.3792, 6.5244), (3.4, 6.6))


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.fixture
def app_key(database: dict[str, str]) -> Iterator[None]:
    """The key the connection's secret is sealed with, made for this run."""
    key = _key("ak-walk-map")
    sc.install_app_keys([key])
    _activate(database["super"], key.key_id)
    yield
    sc.clear_app_keys()


@pytest.fixture
def asked(cast: Cast, app_key: None) -> Iterator[list[str]]:
    """The map connection chosen and switched on. Yields the questions the
    supplier was sent."""
    sent: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(request.url.path)
        longitude, latitude = _POINTS[len(sent) - 1]
        feature = {
            "geometry": {"coordinates": [longitude, latitude]},
            "properties": {
                "full_address": "1 Made-up Road",
                "feature_type": "address",
                "coordinates": {"accuracy": "rooftop"},
            },
        }
        return httpx.Response(200, json={"features": [feature]})

    registry = ConnectorRegistry(
        (GeocodeConnector(transport=httpx.MockTransport(answer)),)
    )
    with tenant_session(cast.engine, cast.organisation) as db:
        connection = create_draft(
            db,
            registry=registry,
            connector_key="map_geocode",
            name="Made-up map",
            tenant_id=cast.organisation,
        )
        targets = (NetworkTarget("192.0.2.0/24", "tcp", 443, 443),)
        put_connector_secret(
            db, connection, "map-key", "made-up-secret", network_targets=targets
        )
        binding = add_binding(db, connection, registry=registry, capability_id=GEOCODE)
        put_config_revision(
            db,
            connection,
            registry=registry,
            config={"supplier": "mapbox"},
            secret_refs={KEY: "map-key"},
            network_targets=targets,
        )
        enable(db, connection, registry=registry, secrets={KEY: "made-up-secret"})
        set_binding_enabled(db, connection, binding, registry=registry, enabled=True)
        checks.set_answers(
            db,
            connection,
            offered=[GEOCODE],
            chosen=[GEOCODE],
            actor_party_id=cast.person("first administrator"),
        )
    connector_source.install_connector_source(lambda: registry)
    try:
        yield sent
    finally:
        connector_source.install_connector_source(None)


@pytest.mark.journey("J17")
def test_staff_look_an_address_up_on_the_map(cast: Cast, asked: list[str]) -> None:
    held = Held()
    key = f"walk:{held.run}"
    with cast.staff("places", PLACES) as ctx:
        an_area(ctx, held, key)
    with cast.acting("desk", "agent") as ctx:
        scope, actor = TenantScope(ctx.tenant_id), UUID(ctx.actor_id)
        opened = new_customer(
            ctx,
            "Walk",
            f"Pinned {held.run[:8]}",
            email=f"pinned-{held.run[:8]}@example.com",
        )
        address = add_address(
            ctx.db,
            scope=scope,
            actor=actor,
            account_id=opened.account.id,
            use_code=sorted(points.by_code(points.ADDRESS_USES_POINT))[0],
            values=AddressValues(UUID(held.ids["area"]), "1 Made-up Road"),
        ).id
    cast.switch_on(ON)

    def look_up(name: str) -> UUID:
        """The address's "Find on the map", then the day job."""
        with cast.acting("desk", "agent") as ctx:
            # a button of the address's own page, not a step of its status
            spec = ADDRESSES.declared.spec
            seen = spec.version.read(ctx, str(address))
            run_action(
                ctx,
                spec,
                "find_position",
                str(address),
                {},
                seen,
                key=f"{key}:{name}",
            )
        cast.run_job(lookup.code, "look_up_points", lookup.jobs)
        with cast.acting("desk", "agent") as ctx:
            return ctx.db.scalars(
                select(CustomerPlaceChange.id).where(
                    CustomerPlaceChange.tenant_id == ctx.tenant_id,
                    CustomerPlaceChange.address_id == address,
                    CustomerPlaceChange.status == "proposed",
                )
            ).one()

    first = look_up("first")
    with cast.acting("desk", "agent") as ctx:
        row = ctx.db.get(CustomerAddress, address)
        assert row.latitude is None, "the point was taken without a person"
        carry_out(ctx, CustomerPlaceChange, "accept", first, key=f"{key}:yes")
    with cast.acting("desk", "agent") as ctx:
        row = ctx.db.get(CustomerAddress, address, populate_existing=True)
        assert row.latitude == Decimal("6.524400"), row.latitude

    second = look_up("second")
    with cast.acting("desk", "agent") as ctx:
        carry_out(
            ctx,
            CustomerPlaceChange,
            "refuse",
            second,
            key=f"{key}:no",
            reason="Made up",
        )
    with cast.acting("desk", "agent") as ctx:
        row = ctx.db.get(CustomerAddress, address, populate_existing=True)
        assert row.latitude == Decimal("6.524400"), "a refused point was taken"
    assert len(asked) == 2, asked
