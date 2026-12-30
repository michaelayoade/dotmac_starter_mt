"""What the connection page adds to an application that composes it."""

from __future__ import annotations

from dataclasses import replace

from dotmac_connector_app_feed import client
from dotmac_integration import flows, screens
from dotmac_kernel import create_app
from dotmac_kernel.web_surfaces import WebNavItem

from app.assembly import assembly


def test_the_lag_has_one_name_default_and_limits() -> None:
    spec = flows.FLOW_SETTINGS[flows.MAX_LAG]
    assert flows.MAX_LAG == "max_lag_minutes" and spec.key == f"flow.{flows.MAX_LAG}"
    assert spec.default == flows.DEFAULT_MAX_LAG_MINUTES == 15
    # The connector's fallback is that same definition, and no configuration
    # holds a second value: the run is handed the list's own.
    assert client.DEFAULT_MAX_LAG_MINUTES is flows.DEFAULT_MAX_LAG_MINUTES
    assert "flows" not in client.CONFIG_SCHEMA["properties"]


def test_an_application_starts_with_the_page_composed() -> None:
    app = create_app(replace(assembly, modules=[*assembly.modules, screens.module]))
    paths = {getattr(route, "path", "") for route in app.routes}
    assert "/admin/connections/{connection_id}/flows/{code}" in paths
    assert any(
        isinstance(item, WebNavItem) and item.code == "integration.connections"
        for item in screens.STAFF_SURFACE.navigation
    )
