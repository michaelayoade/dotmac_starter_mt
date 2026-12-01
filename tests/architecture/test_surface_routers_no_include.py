"""A web surface router never uses ``include_router`` (any FastAPI version).

On FastAPI 0.140 ``router.include_router(child)`` stores one lazy entry that is
not an ``APIRoute``. The kernel's surface checks and web runtime copy
``APIRoute`` objects one by one, so ``surface_router_routes`` refuses such a
router at boot (``RouteCompositionError``). On FastAPI 0.115, which Starter's
main lanes run, ``include_router`` flattens and nothing refuses it - so a
surface written that way would pass Starter CI and break a 0.140 consumer
(ERP v2, Academy) at adoption. This check is static and version independent.

Two rules over ``app/`` and every ``packages/*/src``:

1. a surface module (``web.py``, or anything under a ``web``/``surfaces``
   directory) never calls ``<router>.include_router(...)`` - app-level mounting
   is done by the kernel, not by a surface;
2. a name passed as ``routers=`` / ``web_routers=`` in a manifest or surface
   contribution is never the receiver of ``include_router`` anywhere in the
   same distribution.

Limit, stated: a surface router assembled in another distribution and imported
under a different name is not seen statically; the 0.140 boot refusal
(tests/unit/test_effective_routes.py, run under 0.140 in CI) remains the net.
"""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SURFACE_DIRS = {"web", "surfaces"}


def _distributions() -> dict[str, list[Path]]:
    groups: dict[str, list[Path]] = {"app": sorted((ROOT / "app").rglob("*.py"))}
    for src in sorted((ROOT / "packages").glob("*/src")):
        groups[src.parent.name] = sorted(src.rglob("*.py"))
    return groups


def _name(node: ast.expr) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _surface_router_names(tree: ast.AST) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        for keyword in node.keywords:
            if keyword.arg in {"routers", "web_routers"} and isinstance(
                keyword.value, (ast.Tuple, ast.List)
            ):
                names.update(n for n in map(_name, keyword.value.elts) if n is not None)
    return names


def _include_calls(tree: ast.AST) -> list[tuple[int, str | None]]:
    return [
        (node.lineno, _name(node.func.value))
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "include_router"
    ]


def _is_surface_module(path: Path) -> bool:
    return path.name == "web.py" or bool(SURFACE_DIRS & set(path.parts))


def violations(sources: dict[str, dict[str, str]]) -> list[str]:
    """``{distribution: {relative path: source}}`` -> violation descriptions."""
    found: list[str] = []
    for distribution, files in sources.items():
        trees = {path: ast.parse(text) for path, text in files.items()}
        surface_names: set[str] = set()
        for tree in trees.values():
            surface_names |= _surface_router_names(tree)
        for path, tree in trees.items():
            for line, receiver in _include_calls(tree):
                if _is_surface_module(Path(path)):
                    found.append(f"{distribution}:{path}:{line} surface module")
                elif receiver in surface_names:
                    found.append(
                        f"{distribution}:{path}:{line} {receiver!r} is a surface router"
                    )
    return sorted(found)


def _read_all() -> dict[str, dict[str, str]]:
    return {
        distribution: {
            path.relative_to(ROOT).as_posix(): path.read_text(encoding="utf-8")
            for path in paths
        }
        for distribution, paths in _distributions().items()
    }


def test_no_surface_router_uses_include_router() -> None:
    assert violations(_read_all()) == []


def test_the_scan_reads_real_surface_declarations() -> None:
    """Non-vacuity: the scan must actually find surface routers to guard."""
    names: set[str] = set()
    for files in _read_all().values():
        for text in files.values():
            names |= _surface_router_names(ast.parse(text))
    assert {"web_router"} <= names


def test_the_scan_would_fire() -> None:
    """Sensitivity: both rules flag a planted include_router."""
    planted = {
        "demo": {
            "packages/demo/src/demo/web.py": "r.include_router(child)\n",
            "packages/demo/src/demo/manifest.py": (
                "from x import S\nS(routers=(pages,))\n"
            ),
            "packages/demo/src/demo/other.py": "pages.include_router(child)\n",
            "packages/demo/src/demo/fine.py": "api.include_router(child)\n",
        }
    }
    found = violations(planted)
    assert len(found) == 2
    assert any("web.py" in item for item in found)
    assert any("'pages'" in item for item in found)
