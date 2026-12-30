"""``edit_customer`` takes a version, always.

The argument is required and compared under the account's row lock: there is no
caller that may skip it. A call that passes ``None`` or leaves the argument out
fails here (the legacy handler that had no version in its form is gone).
"""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _calls(source: str) -> list[tuple[int, str]]:
    """``(line, "none" | "missing" | "given")`` for each ``edit_customer`` call."""
    found: list[tuple[int, str]] = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        fn = node.func
        name = fn.attr if isinstance(fn, ast.Attribute) else getattr(fn, "id", "")
        if name != "edit_customer":
            continue
        kw = {k.arg: k.value for k in node.keywords if k.arg}
        if "expected_version" not in kw:
            found.append((node.lineno, "missing"))
        elif isinstance(kw["expected_version"], ast.Constant) and (
            kw["expected_version"].value is None
        ):
            found.append((node.lineno, "none"))
        else:
            found.append((node.lineno, "given"))
    return found


def _scan() -> dict[str, list[tuple[int, str]]]:
    out: dict[str, list[tuple[int, str]]] = {}
    for base in (ROOT / "packages", ROOT / "app"):
        for path in base.rglob("*.py"):
            if "/tests/" in str(path) or "/node_modules/" in str(path):
                continue
            text = path.read_text(encoding="utf-8")
            if "edit_customer" not in text:
                continue
            calls = _calls(text)
            if calls:
                out[str(path.relative_to(ROOT))] = calls
    return out


def test_the_scanner_catches_each_wrong_shape() -> None:
    assert _calls("commands.edit_customer(db, expected_version=None)")[0][1] == "none"
    assert _calls("edit_customer(db)")[0][1] == "missing"
    assert _calls("edit_customer(db, expected_version=v)")[0][1] == "given"
    assert _calls("other(db)") == []


def test_every_edit_customer_call_passes_a_version() -> None:
    scanned = _scan()
    assert (
        scanned
    ), "no edit_customer call found: the scan is looking in the wrong place"
    wrong = {
        path: [c for c in calls if c[1] != "given"] for path, calls in scanned.items()
    }
    wrong = {path: calls for path, calls in wrong.items() if calls}
    assert not wrong, f"edit_customer called without a real version: {wrong}"
