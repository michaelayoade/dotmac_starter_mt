"""The administrator links the other application on the connection pages: adds
it, tests it, turns it on and switches its supplier list on. A vendor there is
read and stands here as an offer; once the connection is paused nothing more is
read. Stood in: the other application's list, served on this computer to the
real feed connector. Written new, not run.
"""

from __future__ import annotations

import re
import socket
from collections.abc import Iterator

import pytest
from dotmac_connector_app_feed.plugin import AppFeedPlugin
from dotmac_integration import ConnectorRegistry, connector_source
from dotmac_kernel.config import settings
from dotmac_kernel.testing.commands import planted
from dotmac_kernel.testing.kind_conformance import World
from dotmac_payables.records import SupplierOffer
from sqlalchemy import select

from tests.scenarios.browser import browsers, said
from tests.scenarios.journey import Held
from tests.scenarios.other_app import _APPLICATION, _READ_KEY, _List, _serving
from tests.scenarios.people import Cast
from tests.scenarios.queued import run_queued
from tests.scenarios.staff_browser import signs_in
from tests.scenarios.test_customer_device import app_key  # noqa: F401
from tests.scenarios.test_device_through_the_acs import own_address  # noqa: F401

_FLOW = "suppliers"


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _offered(cast: Cast) -> list[str]:
    with cast.staff("reading offers", frozenset()) as ctx:
        return sorted(
            ctx.db.scalars(
                select(SupplierOffer.other_id).where(
                    SupplierOffer.tenant_id == ctx.tenant_id
                )
            )
        )


@pytest.mark.journey("J78")
@pytest.mark.usefixtures("app_key", "own_address")
def test_the_other_application_is_linked_on_the_pages(cast: Cast) -> None:
    held = Held()
    name = f"Cable Makers {held.run[:8]}"
    theirs = _List(_FLOW)
    theirs.publish(("v-1", 1, {"name": name}))

    with (
        planted(settings, "environment", "development"),  # plain HTTP to here
        _serving(theirs) as where,
    ):

        def connect(address: tuple[str, int], timeout: float) -> socket.socket:
            return socket.create_connection(where, timeout)

        registry = ConnectorRegistry((AppFeedPlugin(connect=connect),))
        connector_source.install_connector_source(lambda: registry)
        try:
            with browsers(cast) as another:
                office = another()
                signs_in(
                    cast, held, office, f"connector admin {held.run[:12]}", "admin"
                )
                made = office.send(
                    office.open("/admin/connections/new?kind=app_feed"),
                    "/admin/connections/new",
                    kind="app_feed",
                    name=f"Walk other app {held.run[:8]}",
                    c_address="127.0.0.1",
                    c_port="443",
                    c_source_application=_APPLICATION,
                    allowed_range="127.0.0.0/8",
                    p_app_feed_key=_READ_KEY,
                )
                assert made.status_code == 303, "the connection was not added"
                address = made.headers["location"]
                tried = office.send(
                    office.open(address), f"{address}/test", activate="on"
                )
                assert tried.status_code == 303, "the test was not asked for"
                assert run_queued(
                    cast, "integration:connection_test", "connection_test:%"
                )
                page = office.open(address)
                assert f'action="{address}/pause"' in page.text, "not turned on"
                drawn = re.search(
                    rf'name="{_FLOW}__version" value="([^"]+)"', page.text
                )
                assert drawn, "the page offers no supplier list"
                saved = office.send(
                    page,
                    f"{address}/flows/{_FLOW}",
                    **{
                        f"{_FLOW}__version": drawn.group(1),
                        f"{_FLOW}__enabled": "on",
                        f"{_FLOW}__interval_seconds": "0",
                        f"{_FLOW}__batch_limit": "50",
                        f"{_FLOW}__max_retry_wait_seconds": "900",
                        f"{_FLOW}__max_lag_minutes": "15",
                    },
                )
                assert saved.status_code == 303, "the list was not switched on"

                cast.run_job("integration", "engine_tick")
                assert run_queued(cast, "integration:poll", "intg.poll:%"), (
                    "nothing was read"
                )
                clerk = another()
                signs_in(cast, held, clerk, "payables", "payables_clerk")
                listed = clerk.open("/admin/records/supplier_offer")
                assert said(listed, name), "their vendor is not on the page"

                paused = office.send(office.open(address), f"{address}/pause")
                assert paused.status_code == 303, "not paused"
                theirs.publish(("v-2", 1, {"name": f"{name} second"}))
                cast.run_job("integration", "engine_tick")
                # nothing is read now: the walk claims that itself, below
                run_queued(cast, "integration:poll", "intg.poll:%", outcome=None)
                assert _offered(cast) == ["v-1"], "read while paused"
        finally:
            connector_source.install_connector_source(None)
