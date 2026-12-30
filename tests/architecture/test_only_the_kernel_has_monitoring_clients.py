"""ADR-0062 amendment: only the kernel may import a metrics, tracing or
error-reporting client."""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CLIENTS = frozenset(
    {"prometheus_client", "opentelemetry", "sentry_sdk", "statsd", "logging_loki"}
)


def _imports(source: str) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            found.add(node.module.split(".")[0])
        elif (
            isinstance(node, ast.Call)
            and getattr(node.func, "attr", getattr(node.func, "id", None))
            in {"import_module", "__import__"}
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
        ):
            found.add(node.args[0].value.split(".")[0])
    return found & CLIENTS


def test_the_check_sees_an_import() -> None:
    assert _imports("from opentelemetry.sdk import trace") == {"opentelemetry"}
    assert _imports("def f():\n    import sentry_sdk") == {"sentry_sdk"}
    assert _imports('importlib.import_module("sentry_sdk")') == {"sentry_sdk"}


def test_no_other_package_imports_a_client() -> None:
    offenders = [
        str(path.relative_to(ROOT))
        for top in (ROOT / "packages", ROOT / "app")
        for path in top.rglob("*.py")
        if "dotmac-kernel" not in path.parts
        and "tests" not in path.parts
        and _imports(path.read_text(encoding="utf-8"))
    ]
    assert offenders == []
