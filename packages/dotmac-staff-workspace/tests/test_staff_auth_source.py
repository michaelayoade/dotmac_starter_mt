"""Source-level guarantees that need no database."""

from __future__ import annotations

import ast
import sys
import tomllib
from pathlib import Path

import dotmac_ui

SRC = Path(__file__).resolve().parents[1] / "src" / "dotmac_staff_workspace" / "signin"
_DECLARED = tomllib.loads(
    (Path(__file__).resolve().parents[1] / "pyproject.toml").read_text()
)["tool"]["poetry"]["dependencies"]
#: The standard library, this package, and what its pyproject declares.
#: `starlette` is FastAPI's own base and follows from declaring FastAPI.
ALLOWED_ROOTS = (
    set(sys.stdlib_module_names)
    | {"dotmac_staff_workspace"}
    | {name.replace("-", "_") for name in _DECLARED if name != "python"}
    | ({"starlette"} if "fastapi" in _DECLARED else set())
)


def _modules():
    for path in sorted(SRC.glob("*.py")):
        yield path, ast.parse(path.read_text())


def test_sign_in_imports_only_declared_dependencies():
    for path, tree in _modules():
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                names = [node.module or ""]
            for name in names:
                assert (
                    name.split(".")[0] in ALLOWED_ROOTS
                ), f"{path.name} imports {name}"


def test_nothing_prints_or_logs_and_no_route_queries_the_database():
    for path, tree in _modules():
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                func = node.func
                name = getattr(func, "id", getattr(func, "attr", ""))
                assert name not in {
                    "print",
                    "getLogger",
                    "debug",
                    "info",
                    "warning",
                    "error",
                    "exception",
                }, f"{path.name} calls {name}"
            if isinstance(node, ast.Name) and node.id in {"logging", "logger"}:
                raise AssertionError(f"{path.name} uses {node.id}")
    web = (SRC / "web.py").read_text()
    for forbidden in ("db.query(", "db.execute(", "select("):
        assert forbidden not in web


def test_the_login_page_has_no_script_and_no_inline_style():
    page = (SRC / "templates" / "login.html").read_text()
    card = (
        Path(dotmac_ui.__file__).parent
        / "templates/dotmac_ui/components/login_card.html"
    ).read_text()
    body = page.split("#}", 1)[1] + card.split("#}", 1)[1]
    assert "<script" not in body.lower()
    assert " style=" not in body.lower()
    assert 'name="csrf_token"' in body and 'method="post"' in body
    assert 'type="password"' in body and 'autocomplete="current-password"' in body
    assert "http://" not in body and "https://" not in body
