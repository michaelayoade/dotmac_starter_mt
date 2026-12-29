"""Every one-time key a package builds is of a kind the kernel takes.

``Key(kind, value)`` raises when it is built with another kind, so the button or
the file behind it ends in an error every time. Source is read; nothing is run.
The kinds are read from the kernel's own ``_KEY_KINDS``. Not seen: a kind held
in a variable.
"""

from __future__ import annotations

import ast
from collections.abc import Iterable, Iterator
from pathlib import Path


def taken(root: Path) -> frozenset[str]:
    path = root / "packages/dotmac-kernel/src/dotmac_kernel/commands.py"
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "_KEY_KINDS" for t in node.targets
        ):
            return frozenset(
                c.value for c in ast.walk(node.value) if isinstance(c, ast.Constant)
            )
    raise ValueError("_KEY_KINDS is not in the kernel's commands.py")


def _said(node: ast.expr) -> Iterator[object]:
    """The literal kinds an expression can give."""
    if isinstance(node, ast.Constant):
        yield node.value
    elif isinstance(node, ast.IfExp):
        yield from _said(node.body)
        yield from _said(node.orelse)
    elif isinstance(node, ast.BoolOp):
        for value in node.values:
            yield from _said(value)


def faults(root: Path, files: Iterable[Path]) -> list[tuple[str, int, str]]:
    """(file, line, text) of every key of a kind the kernel refuses."""
    kinds = taken(root)
    found = []
    for path in sorted(files):
        source = path.read_text(encoding="utf-8")
        if "Key(" not in source:
            continue
        tree = ast.parse(source, filename=str(path))
        imported = any(
            isinstance(node, ast.ImportFrom)
            and node.module in ("dotmac_kernel.commands", "dotmac_kernel")
            and any(name.name == "Key" and not name.asname for name in node.names)
            for node in ast.walk(tree)
        )
        if not imported:
            continue
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "Key"
                and node.args
            ):
                for kind in _said(node.args[0]):
                    if kind not in kinds:
                        found.append(
                            (
                                path.relative_to(root).as_posix(),
                                node.lineno,
                                f"one-time key of kind {kind!r}; "
                                f"the kernel takes {sorted(kinds)}",
                            )
                        )
    return found
