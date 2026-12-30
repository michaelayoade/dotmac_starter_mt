"""A route writes no file itself: it goes through ``list_export``, which checks
the right and the limit and writes the audit entry. There is no exception list.

What this sees is a route module naming a low-level writer. It does not follow a
call into another module.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
WRITER_MODULES = {
    "dotmac_kernel.tabular",
    "dotmac_kernel.list_export",
    "dotmac_reporting.tabular",
    "dotmac_reporting",
}
WRITERS = {
    "csv_bytes",
    "csv_chunks",
    "csv_sections",
    "write_csv",
    "fixed_xlsx",
    # Headings are text a caller chooses: only the import job's template writer.
    "template_bytes",
    "xlsx_bytes",
    "xlsx_chunks",
}
_VERBS = {
    "get",
    "post",
    "put",
    "patch",
    "delete",
    "api_route",
    "add_api_route",
}


def _dotted(node: ast.expr) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return f"{_dotted(node.value)}.{node.attr}"
    return ""


def _serves(tree: ast.Module) -> bool:
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = _dotted(node.func)
        if name.rsplit(".", 1)[-1] in {"APIRouter", "add_api_route"}:
            return True
        owner, _, verb = name.rpartition(".")
        if verb in _VERBS and owner.rsplit(".", 1)[-1].endswith(("router", "app")):
            return True
    return False


def direct_writes(source: str) -> set[str]:
    """The writers a route module names; empty for a module without routes."""
    tree = ast.parse(source)
    if not _serves(tree):
        return set()
    found: set[str] = set()
    modules: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name in WRITER_MODULES:
                    modules[alias.asname or alias.name] = alias.name
        elif isinstance(node, ast.ImportFrom) and node.module:
            for alias in node.names:
                if node.module in WRITER_MODULES and alias.name in WRITERS:
                    found.add(alias.name)
                full = f"{node.module}.{alias.name}"
                if full in WRITER_MODULES:
                    modules[alias.asname or alias.name] = full
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Attribute)
            and node.attr in WRITERS
            and _dotted(node.value) in modules
        ):
            found.add(node.attr)
    return found


def test_no_route_calls_a_writer_directly() -> None:
    files = [*ROOT.glob("app/**/*.py"), *ROOT.glob("packages/*/src/**/*.py")]
    served = 0
    bad: dict[str, set[str]] = {}
    for path in files:
        source = path.read_text()
        served += _serves(ast.parse(source))
        if found := direct_writes(source):
            bad[str(path.relative_to(ROOT))] = found
    assert served > 30  # the scan reaches the routes
    assert bad == {}


@pytest.mark.parametrize(
    "imports",
    [
        "from dotmac_kernel.tabular import xlsx_bytes\n",
        "from dotmac_kernel.tabular import template_bytes\n",
        "from dotmac_kernel.list_export import write_csv as w\n",
        "from dotmac_kernel import tabular\nx = tabular.xlsx_bytes\n",
        "import dotmac_kernel.tabular\nx = dotmac_kernel.tabular.csv_bytes\n",
        "from dotmac_reporting import tabular as t\nx = t.csv_chunks\n",
    ],
)
def test_the_guard_bites_on_a_planted_route(imports: str) -> None:
    route = 'router = APIRouter()\n@router.get("/x")\ndef x(): ...\n'
    assert direct_writes(imports + route)
    assert not direct_writes(imports)  # a service is not a route
    assert not direct_writes("from dotmac_kernel.tabular import Sheet\n" + route)
