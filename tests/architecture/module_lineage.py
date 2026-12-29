"""Read a module's whole migration lineage, not only its root revision.

The shape checks of response-obligations and surveys read ``*_0001`` alone, so
every table, requirement and vocabulary a later revision added was reported as
a mismatch with the manifest (and none of it was checked for row security).
"""

from __future__ import annotations

import ast
import re
from pathlib import Path


def lineage(versions: Path) -> list[str]:
    """Migration sources from the root on; refuses a gap or a second head."""
    found: dict[str | None, tuple[str, str]] = {}
    for path in sorted(versions.glob("*.py")):
        if path.name == "__init__.py":
            continue
        source = path.read_text("utf-8")
        down = assigned(source, "down_revision")
        assert down not in found, f"{path.name}: two revisions follow {down}"
        found[down] = (assigned(source, "revision"), source)
    chain: list[str] = []
    head: str | None = None
    while head in found:
        head, source = found[head]
        chain.append(source)
    assert len(chain) == len(found), "a revision is not on the chain"
    return chain


def assigned(source: str, name: str) -> object:
    """The literal a module-level ``name = ...`` holds, or ``None``."""
    for node in ast.parse(source).body:
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == name for t in node.targets
        ):
            return ast.literal_eval(node.value)
    return None


def required(chain: list[str]) -> set[str]:
    return {name for source in chain for name in assigned(source, "REQUIRES") or ()}


def created_tables(chain: list[str]) -> set[str]:
    return {
        node.args[0].value
        for source in chain
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "create_table"
        and isinstance(node.args[0], ast.Constant)
    }


def unprotected(chain: list[str], schema: str, table: str) -> list[str]:
    """What the revision that secures ``table`` lacks. A root revision secures
    its tables in a loop (``{table}``); a later one names each."""
    wanted = (
        "ALTER TABLE {s}.{t} ENABLE ROW LEVEL SECURITY",
        "ALTER TABLE {s}.{t} FORCE ROW LEVEL SECURITY",
        "ON {s}.{t} ",
        "ON {s}.{t} TO app_user",
    )
    best: list[str] | None = None
    for source in chain:
        # join SQL written as adjacent string literals, and collapse layout
        text = " ".join(re.sub(r'"\s*\n\s*f?"', "", source).split()) + " "
        names = [table]
        if f'"{table}"' in text and "{table}" in text:
            names.append("{table}")
        for name in names:
            missing = [w for w in wanted if w.format(s=schema, t=name) not in text]
            if best is None or len(missing) < len(best):
                best = missing
    return [w.format(s=schema, t=table) for w in (wanted if best is None else best)]
