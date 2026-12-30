"""The engine keeps only the answer fields a change connector declares, so each
connector must declare exactly what its changes answer."""

from __future__ import annotations

import ast
import inspect

import pytest

pytest.importorskip("dotmac_connector_routeros")
pytest.importorskip("dotmac_connector_genieacs")
pytest.importorskip("dotmac_connector_olt_cli")

from dotmac_connector_genieacs import PLUGIN as ACS  # noqa: E402
from dotmac_connector_genieacs import operations  # noqa: E402
from dotmac_connector_olt_cli import PLUGIN as OLT  # noqa: E402
from dotmac_connector_routeros import PLUGIN as ROUTER  # noqa: E402
from dotmac_connector_routeros import blocks, changes  # noqa: E402
from dotmac_integration.query_contract import _declared_only  # noqa: E402
from dotmac_integration.secret_refs import names_secret  # noqa: E402
from dotmac_integration.spi import (  # noqa: E402
    ConnectorMode,
    QueryResult,
    QueryStatus,
)

#: Passed to ``result`` as ``**versions``.
VERSIONS = {"previous_version", "wished_version"}


def _answered(*modules: object) -> set[str]:
    """Every keyword a module hands to ``result`` as an answer field."""
    found: set[str] = set()
    for module in modules:
        for node in ast.walk(ast.parse(inspect.getsource(module))):
            if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "result":
                for keyword in node.keywords:
                    if keyword.arg:
                        found.add(keyword.arg)
                    else:
                        assert ast.unparse(keyword.value) == "versions"
                        found |= VERSIONS
    return found - {"status", "code", "ref"}


def _declared(plugin: object) -> set[str]:
    return {name for names in plugin.answer_fields.values() for name in names}


@pytest.mark.parametrize(
    ("plugin", "modules"), [(ACS, (operations,)), (ROUTER, (changes, blocks))]
)
def test_what_is_answered_is_what_is_declared(plugin, modules) -> None:
    assert _declared(plugin) == _answered(*modules)


@pytest.mark.parametrize("plugin", [ACS, ROUTER])
def test_only_change_capabilities_declare(plugin) -> None:
    changing = {
        declared.capability_id
        for declared in plugin.manifest.capabilities
        if ConnectorMode.PROVISION in declared.modes
    }
    assert set(plugin.answer_fields) <= changing


def test_every_olt_read_declares_its_answer() -> None:
    reads = {declared.capability_id for declared in OLT.manifest.capabilities}
    assert set(OLT.answer_fields) == reads


@pytest.mark.parametrize("plugin", [ACS, ROUTER, OLT])
def test_no_field_names_a_secret(plugin) -> None:
    assert not [name for name in _declared(plugin) if names_secret(name)]


def test_a_read_keeps_only_what_is_declared() -> None:
    answer = QueryResult(QueryStatus.SUCCEEDED, {"onts": [], "banner": "invented"})
    capability = OLT.manifest.capabilities[0].capability_id
    assert set(_declared_only(OLT, capability, answer).observation) == {"onts"}
    assert _declared_only(ACS, "acs.device.find.v1", answer) is answer
