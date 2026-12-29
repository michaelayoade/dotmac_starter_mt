"""A declared page's title is written once, on its `WebPage`.

A handler that also passes `page_title` answers 500 in the composed app, and a
test that mounts the bare router does not see it.
"""

from __future__ import annotations

import ast
import importlib
import inspect
from collections.abc import Iterator
from pathlib import Path

from dotmac_kernel.platform_web import PLATFORM_WEB_SURFACE
from dotmac_kernel.web_surfaces import WebSurfaceContribution, surface_router_routes

PACKAGES = Path(__file__).resolve().parents[2] / "packages"


def _surfaces() -> Iterator[tuple[str, WebSurfaceContribution]]:
    """The platform surface and every surface a package's manifest contributes."""
    yield "kernel_platform", PLATFORM_WEB_SURFACE
    for manifest in sorted(PACKAGES.glob("*/src/*/manifest.py")):
        name = manifest.parent.name
        loaded = importlib.import_module(f"{name}.manifest")
        for surface in getattr(getattr(loaded, "module", None), "web_surfaces", ()):
            yield name, surface


#: The one guard under which a handler may name a title: the route is no page.
_NOT_A_PAGE = "'page', None) is None"


def _reached(node: ast.AST) -> Iterator[ast.AST]:
    """Every node below, but not the body of an `if this is not a page`."""
    yield node
    guarded = isinstance(node, ast.If) and ast.unparse(node.test).endswith(_NOT_A_PAGE)
    for child in ast.iter_child_nodes(node):
        if not (guarded and child in node.body):
            yield from _reached(child)


def passes_page_title(handler) -> bool:
    """Whether the handler, or a function of its module that it names, writes a
    `page_title` key or argument."""
    module = inspect.getmodule(handler)
    functions = {
        node.name: node
        for node in ast.walk(ast.parse(inspect.getsource(module)))
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
    }
    waiting, seen = [handler.__name__], set()
    while waiting:
        name = waiting.pop()
        if name in seen or name not in functions:
            continue
        seen.add(name)
        for node in _reached(functions[name]):
            if isinstance(node, ast.Name):
                waiting.append(node.id)
            elif isinstance(node, ast.Constant) and node.value == "page_title":
                return True
            elif isinstance(node, ast.keyword) and node.arg == "page_title":
                return True
    return False


def _titled() -> dict:
    return {"page_title": "Planted"}


def _planted_handler() -> dict:
    return _titled()


def _guarded_handler(surface: object) -> dict:
    if getattr(surface, "page", None) is None:
        return {"page_title": "A refused post"}
    return {}


def test_the_rule_sees_a_title_passed_through_a_helper() -> None:
    assert passes_page_title(_planted_handler)
    assert not passes_page_title(_guarded_handler)


def test_no_handler_of_a_declared_page_passes_page_title() -> None:
    found, checked = [], 0
    for owner, surface in _surfaces():
        declared = {page.route_name for page in surface.pages}
        for router in surface.routers:
            for route in surface_router_routes(router, owner=owner, code=surface.code):
                if route.name in declared and "GET" in route.methods:
                    checked += 1
                    if passes_page_title(route.endpoint):
                        found.append(f"{owner}.{surface.code}:{route.name}")
    assert checked > 25, "the walk found too few declared pages"
    assert not found, f"the WebPage already names these: {found}"
