"""What may travel between applications, and which version counts. Not run."""

from __future__ import annotations

import ast
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import dotmac_inventory
import pytest
from dotmac_compliance_reporting.manifest import module as compliance
from dotmac_connector_app_feed.plugin import _event
from dotmac_integration import feed_versions
from dotmac_integration.flows import FLOW_POINT
from dotmac_inventory import stock_share
from dotmac_inventory.manifest import module
from dotmac_kernel.app_factory import _check_list_scopes
from dotmac_kernel.permissions import PermissionCatalogue

from app.example.figures_flow import with_other_figures
from app.example.stock_flow import STOCK, with_other_stock

_NEVER = ("cost", "value", "price", "currency", "account", "supplier", "holder")
_NOON = datetime(2026, 12, 27, 12, tzinfo=UTC)


def test_only_agreed_fields_travel() -> None:
    row = SimpleNamespace(
        **dict.fromkeys(stock_share._FIELDS),
    )

    assert set(stock_share._said(row)) == stock_share._FIELDS
    assert not [f for f in stock_share._FIELDS if any(word in f for word in _NEVER)]
    assert not stock_share.DECLARATION.contact_fields


def test_inventory_imports_nothing_of_the_integrator() -> None:
    for path in Path(dotmac_inventory.__file__).parent.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom):
                assert not str(node.module).startswith("dotmac_integration"), path


def test_every_job_is_the_packages_own() -> None:
    for job in with_other_stock(module).jobs:
        assert job.handler.startswith("dotmac_inventory.")
    for job in with_other_figures(compliance).jobs:
        assert job.handler.startswith("dotmac_compliance_reporting.")


def test_the_app_composes_the_flow() -> None:
    composed = with_other_stock(module)

    assert "integration" in composed.dependencies
    assert "integration" not in module.dependencies
    assert any(
        c.point == FLOW_POINT and c.value is STOCK for c in composed.contributions
    )


class Db:
    def __init__(self, held):
        self.held = held

    def scalar(self, _statement):
        return self.held

    def scalars(self, _statement):
        return [self.held]


def _arrived(version: int, restore: str = ""):
    return SimpleNamespace(
        tenant_id=uuid4(),
        installation_id=uuid4(),
        event_type="app.feed.record",
        payload={
            "resource": "stock",
            "id": "r1",
            "version": version,
            "restore": restore,
        },
    )


@pytest.mark.parametrize(
    ("version", "restore", "later", "old"),
    [
        (4, "", 1, True),  # an older version
        (5, "", 1, False),  # the same again
        (6, "", 1, False),
        (2, "restored", 1, False),  # a restored publisher counts again
        (9, "restored", -1, True),  # received before what was applied
    ],
)
def test_which_version_counts(version, restore, later, old) -> None:
    held = SimpleNamespace(mark="", version=5, received_at=_NOON)
    received = _NOON + timedelta(minutes=later)

    assert (
        feed_versions.superseded(Db(held), _arrived(version, restore), received) is old
    )


def test_the_restore_mark_is_another_event() -> None:
    item = SimpleNamespace(id="r1", version=3, updated_at="", deleted=False, record={})
    settings = SimpleNamespace(source_application="fin")

    plain = _event(settings, "stock", item, "", "")
    after = _event(settings, "stock", item, "mark-2", "")

    assert plain.provider_event_id != after.provider_event_id
    assert after.payload["restore"] == "mark-2"


def test_a_list_nobody_could_read_stops_the_start() -> None:
    silent = SimpleNamespace(
        code="inventory", api_routers=(stock_share.router,), permissions=()
    )

    with pytest.raises(ValueError, match="no key can carry"):
        _check_list_scopes([silent], PermissionCatalogue.from_manifests([]))
    _check_list_scopes([module], PermissionCatalogue.from_manifests([module]))
