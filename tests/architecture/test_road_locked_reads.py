"""A module on the command road reads each row again.

A query for a mapped row hands back what the session already held, locked or
not, so a figure decided or added up after a lock can be an old one. A module
that declares commands therefore reads every row, locked or not, with
``populate_existing``. Columns (``select(Item.id)``) always come from the
database. Sessions of the kernel do not flush by themselves, so a change is
flushed before the row is read again.

Not seen: an entity passed in a lower-case variable, and attributes loaded
through a relationship (inventory declares none).

For billing, when issue moves to the command road: it must save the caller's
changes to the document before it locks it, or the command refuses.
"""

from __future__ import annotations

import ast
import importlib
from collections.abc import Iterator
from pathlib import Path

PACKAGES = Path(__file__).resolve().parents[2] / "packages"


def _declares_commands(package: str) -> bool:
    try:
        manifest = importlib.import_module(f"{package}.manifest")
    except ModuleNotFoundError:
        return False
    return any(getattr(value, "commands", None) for value in vars(manifest).values())


def _says_true(call: ast.Call, name: str) -> bool:
    return any(
        word.arg == name
        and isinstance(word.value, ast.Constant)
        and word.value.value is True
        for word in call.keywords
    )


def _chain(call: ast.expr) -> Iterator[ast.Call]:
    """``call`` and each call it is chained onto."""
    while isinstance(call, ast.Call):
        yield call
        if not isinstance(call.func, ast.Attribute):
            return
        call = call.func.value


def _reads_rows(call: ast.Call) -> bool:
    """``select(Item)``, ``db.query(Item)`` or ``db.get(Item, key)``."""
    name = call.func.attr if isinstance(call.func, ast.Attribute) else None
    name = call.func.id if isinstance(call.func, ast.Name) else name
    wanted = call.args if name in {"select", "query"} else call.args[:1]
    if name == "get" and len(call.args) < 2:
        return False
    return name in {"select", "query", "get"} and any(
        isinstance(arg, ast.Name) and arg.id[:1].isupper() for arg in wanted
    )


def _locks(call: ast.Call) -> bool:
    if isinstance(call.func, ast.Attribute) and call.func.attr == "with_for_update":
        return True
    return any(word.arg == "with_for_update" for word in call.keywords)


def _stale(source: str) -> list[int]:
    """Lines that read or lock a row and keep what was read before."""
    calls = [n for n in ast.walk(ast.parse(source)) if isinstance(n, ast.Call)]
    again: set[ast.Call] = set()
    for call in calls:
        chain = list(_chain(call))
        if any(_says_true(link, "populate_existing") for link in chain):
            again.update(chain)
    return sorted(
        {
            call.lineno
            for call in calls
            if call not in again and (_locks(call) or _reads_rows(call))
        }
    )


def test_no_module_on_the_road_keeps_a_row_read_before() -> None:
    on_the_road = sorted(
        path.name
        for path in PACKAGES.glob("*/src/*")
        if path.name != "dotmac_kernel" and _declares_commands(path.name)
    )
    assert "dotmac_inventory" in on_the_road
    found = [
        f"{path.relative_to(PACKAGES)}:{line}"
        for package in on_the_road
        for path in sorted(PACKAGES.glob(f"*/src/{package}/**/*.py"))
        if "migrations" not in path.parts
        for line in _stale(path.read_text(encoding="utf-8"))
    ]
    assert found == []


def test_each_way_of_keeping_an_old_row_is_named() -> None:
    source = """
a = db.scalar(select(A).where(A.id == i).with_for_update())
b = db.scalar(
    select(B).with_for_update().execution_options(populate_existing=True)
)
c = db.scalar(
    select(C).execution_options(populate_existing=True).with_for_update()
)
d = db.get(D, i, with_for_update=True)
e = db.get(E, i, with_for_update=True, populate_existing=True)
f = db.scalar(select(F).with_for_update().execution_options(populate_existing=False))
g = db.scalars(select(G).where(G.id == i)).all()
h = db.scalars(select(H).execution_options(populate_existing=True)).all()
i = db.scalar(select(I.id).where(I.id == i))
j = db.get(J, i)
k = db.get(K, i, populate_existing=True)
"""
    assert _stale(source) == [2, 9, 11, 12, 15]
