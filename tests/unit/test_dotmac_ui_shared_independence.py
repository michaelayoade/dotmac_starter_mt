"""The shared UI parts stay portable to any app (Sub v2, the reference app).

Ported from the Sub test of the same name. They hold no database models, no web
framework, no fixed staff address, and no script that a `script-src 'self'`
policy would refuse.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import dotmac_ui
import pytest

PKG = Path(dotmac_ui.__file__).resolve().parent
SHARED_PYTHON = tuple(
    PKG / f"{name}.py"
    for name in (
        "values",
        "lists",
        "filters",
        "entities",
        "relations",
        "previews",
        "navigation",
    )
)
SHARED_SCRIPTS = tuple(sorted((PKG / "static" / "dotmac-ui" / "js").glob("*.js")))
FORBIDDEN_IMPORTS = {
    "sqlalchemy",
    "fastapi",
    "starlette",
    "jinja2",
    "dotmac_kernel",
    "app",
    "pydantic",
}


def _imported(path: Path) -> set[str]:
    modules: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module)
    return modules


@pytest.mark.parametrize("path", SHARED_PYTHON, ids=lambda p: p.name)
def test_shared_python_imports_only_the_standard_library_and_itself(path: Path) -> None:
    bad = {m for m in _imported(path) if m.split(".")[0] in FORBIDDEN_IMPORTS}
    assert not bad, f"{path.name} imports {sorted(bad)}"
    own = {m for m in _imported(path) if m.startswith("dotmac_")}
    assert all(m.startswith("dotmac_ui.") for m in own), own


@pytest.mark.parametrize("path", SHARED_PYTHON, ids=lambda p: p.name)
def test_shared_python_holds_no_admin_address(path: Path) -> None:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    docstrings = {
        id(node.body[0].value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef)
        and node.body
        and isinstance(node.body[0], ast.Expr)
        and isinstance(node.body[0].value, ast.Constant)
    }
    bad = [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and id(node) not in docstrings
        and "/admin" in node.value
    ]
    assert not bad, f"{path.name} holds {bad}"


@pytest.mark.parametrize("path", SHARED_SCRIPTS, ids=lambda p: p.name)
def test_shared_scripts_write_no_admin_address(path: Path) -> None:
    text = re.sub(r"//[^\n]*", "", path.read_text(encoding="utf-8"))
    assert "/admin" not in text


def test_the_screen_stylesheet_never_hardcodes_a_colour_or_a_dark_rule() -> None:
    css = dotmac_ui.stylesheet_path().read_text(encoding="utf-8")
    block = css[css.index(".dmui-button {") :]
    assert not re.findall(r"#[0-9a-fA-F]{3,8}\b|\brgba?\(|\bhsla?\(", block)
    assert "prefers-color-scheme" not in block  # dark mode is the tokens' job


def test_touch_targets_are_44px_and_compact_sizes_stay_for_a_mouse() -> None:
    css = dotmac_ui.stylesheet_path().read_text(encoding="utf-8")
    coarse = css[css.index("@media (pointer: coarse)") :]
    assert "min-block-size: 2.75rem" in coarse
    for selector in (
        ".dmui-button",
        ".dmui-field__control",
        ".dmui-workspace-menu__trigger",
    ):
        assert selector in coarse.split("}")[0]
    assert re.search(r"\.dmui-shell__main \{[^}]*min-inline-size: 0", css)
