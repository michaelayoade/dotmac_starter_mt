"""Network control asks a kind for an ability and never compares its name."""

from __future__ import annotations

import ast
from pathlib import Path

from dotmac_network_control import kinds

NAMES = {"radius", "acs", "routeros", "olt", "snmp", "none"}
SOURCE = Path(kinds.__file__).parent


def _names(node: ast.expr) -> set[str]:
    parts = node.elts if isinstance(node, ast.Tuple | ast.Set | ast.List) else [node]
    return {p.value for p in parts if isinstance(p, ast.Constant) and p.value in NAMES}


def test_no_code_compares_a_kind_by_name() -> None:
    found = []
    for path in SOURCE.rglob("*.py"):
        if "migrations" in path.parts:
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            if not isinstance(node, ast.Compare):
                continue
            sides = [node.left, *node.comparators]
            said = ast.unparse(node)
            about_kind = "device_type" in said or said.startswith("kind ")
            if about_kind and any(_names(side) for side in sides):
                found.append(f"{path.name}:{node.lineno} {said}")
    assert found == []


def test_what_a_kind_does_not_say_protects() -> None:
    unknown = kinds.of("made-up")
    assert unknown.opened_one_by_one and unknown.hourly_limit and unknown.config_first
    assert not (unknown.sign_in or unknown.attached or unknown.sealed_values)
    assert not unknown.vacant
    assert kinds.codes("vacant") == (kinds.VACANT,)


def test_only_a_sign_in_server_holds_sign_ins() -> None:
    assert kinds.codes("sign_in") == ("radius",)
    assert kinds.written("opened_one_by_one") == {"olt.ont.change.v1"}
