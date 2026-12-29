"""A redirect or a link built from a request parameter goes through the kernel's
``safe_next_url``: any function that reads ``next`` (or ``return_to``) from the
query or the form must call it, in the same function."""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
NAMES = {"next", "next_url", "return_to", "redirect_to"}


def _functions_missing_the_check(source: str) -> list[str]:
    bad: list[str] = []
    for fn in ast.walk(ast.parse(source)):
        if not isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        reads = False
        checks = False
        for node in ast.walk(fn):
            if isinstance(node, ast.Call):
                f = node.func
                name = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")
                if name == "safe_next_url":
                    checks = True
                if (
                    name == "get"
                    and isinstance(f, ast.Attribute)
                    and isinstance(f.value, ast.Attribute)
                    and f.value.attr in ("query_params", "path_params")
                    and node.args
                    and isinstance(node.args[0], ast.Constant)
                    and node.args[0].value in NAMES
                ):
                    reads = True
            if (
                isinstance(node, ast.Subscript)
                and isinstance(node.value, ast.Attribute)
                and node.value.attr == "query_params"
                and isinstance(node.slice, ast.Constant)
                and node.slice.value in NAMES
            ):
                reads = True
        if reads and not checks:
            bad.append(fn.name)
    return bad


def test_the_scanner_finds_an_unchecked_read_and_accepts_a_checked_one() -> None:
    careless = "def f(request):\n    return request.query_params.get('next')\n"
    careful = (
        "def f(request):\n"
        "    return safe_next_url(request.query_params.get('next'), default='')\n"
    )
    assert _functions_missing_the_check(careless) == ["f"]
    assert _functions_missing_the_check(careful) == []


def test_every_function_that_reads_next_checks_it() -> None:
    found = 0
    wrong: dict[str, list[str]] = {}
    for base in (ROOT / "packages", ROOT / "app"):
        for path in base.rglob("*.py"):
            text = path.read_text(encoding="utf-8")
            if "query_params" not in text or "/tests/" in str(path):
                continue
            found += 1
            bad = _functions_missing_the_check(text)
            if bad:
                wrong[str(path.relative_to(ROOT))] = bad
    assert found, "the scan looked in the wrong place"
    assert not wrong, f"read ?next= without safe_next_url: {wrong}"
