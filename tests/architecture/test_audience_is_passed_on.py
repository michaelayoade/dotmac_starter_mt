"""The audience of a reader is the asker's, passed on. A fixed ``STAFF`` would
answer a customer as staff, so only the places that open an app's staff pages
(and the test kit) may name one."""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
#: File: how many contexts it may open as staff, and why.
STAFF_PAGES = {
    # the staff workspace signs in staff only
    "packages/dotmac-staff-workspace/src/dotmac_staff_workspace/list_runtime.py": 1,
    # the staff page of the reports
    "packages/dotmac-reporting/src/dotmac_reporting/web.py": 1,
    # the test kit
    "packages/dotmac-kernel/src/dotmac_kernel/testing/commands.py": 1,
    # to be repaired by batch/exports, which owns the file; then delete the line
    "packages/dotmac-kernel/src/dotmac_kernel/dataset_export.py": 1,
}


def _fixed(value: ast.expr) -> bool:
    if isinstance(value, ast.Name):
        return value.id == "STAFF"
    if isinstance(value, ast.Attribute):
        return value.attr == "STAFF"
    return isinstance(value, ast.Constant) and value.value == "staff"


def fixed_audiences(source: str) -> int:
    found = 0
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        name = getattr(node.func, "id", getattr(node.func, "attr", ""))
        if name not in ("Viewer", "ListContext", "replace"):
            continue
        given = [k.value for k in node.keywords if k.arg == "audience"]
        if name == "Viewer" and len(node.args) > 2:
            given.append(node.args[2])
        found += sum(_fixed(v) for v in given)
    return found


def test_no_reader_or_action_is_told_a_fixed_audience() -> None:
    found = {}
    for path in [*ROOT.glob("packages/*/src/**/*.py"), *ROOT.glob("app/**/*.py")]:
        if count := fixed_audiences(path.read_text()):
            found[path.relative_to(ROOT).as_posix()] = count
    assert found == STAFF_PAGES


def test_the_check_sees_each_way_of_fixing_it() -> None:
    for planted in (
        "Viewer(p, holds, STAFF)",
        "ListContext(db, t, a, i, n, audience='staff')",
        "replace(ctx, audience=lists.STAFF)",
    ):
        assert fixed_audiences(planted) == 1, planted
    assert fixed_audiences("Viewer(p, holds, ctx.audience)") == 0
