"""What a definition alone gives: list, record page, forms, actions and API."""

from __future__ import annotations

from dotmac_banking.manifest import module as banking
from dotmac_banking.models import Payee
from dotmac_inventory.manifest import module as inventory
from dotmac_kernel.doctype_resource import resource

PAYEE = resource(Payee)


def _fields(code: str) -> set[str]:
    return {f.name for f in PAYEE.kind.declared.spec.action(code).fields}


def test_the_forms_and_actions_come_from_the_definition() -> None:
    assert _fields("create") == {"name", "payee_type", "name_patterns", "notes"}
    assert _fields("change") == {"name", "payee_type", "name_patterns", "notes"}
    assert [a.code for a in PAYEE.kind.declared.spec.actions] == [
        "create",
        "change",
        "switch_on",
        "switch_off",
    ]


def test_a_fixed_field_is_not_on_the_change_form() -> None:
    spec = inventory.lists[0]
    assert "code" in {f.name for f in spec.action("create").fields}
    assert "code" not in {f.name for f in spec.action("change").fields}


def test_the_module_declares_every_road() -> None:
    assert banking.lists and banking.records and banking.datasets
    routes = {
        (method, route.path)
        for router in banking.api_routers
        for route in router.routes
        for method in route.methods
    }
    assert ("POST", "/api/v1/banking/payees") in routes
    assert ("PATCH", "/api/v1/banking/payees/{record_id}") in routes


def test_a_file_may_head_a_column_with_the_label() -> None:
    assert PAYEE.headings["Name"] == PAYEE.headings["name"] == "name"
