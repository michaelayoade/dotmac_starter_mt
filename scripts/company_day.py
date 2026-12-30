"""A day taken from world time, in the product (D-1874).

Money is booked and periods are counted by the company's day
(`dotmac_kernel.display.company_day`). Between midnight and one o'clock in
Lagos the world's day is still the day before, and on the first of a month the
month before. The rules are narrow, and there is no list of files:

1. ``date.today()``, ``datetime.today()``.
2. ``.date()``, or a ``strftime`` or formatted value (``f"{at:%Y-%m-%d}"``)
   without the hour, on a moment: the clock read
   in world time (``datetime.now(UTC)``, ``_now()``), a name it was put in, one
   moved by a span, ``.astimezone(UTC)``, or a value named ``..._at``, ``now``,
   ``moment``. A clock read in a zone, and ``.astimezone(zone)``, are right.
   ``.date()`` also on ``fromisoformat`` of an ``..._at`` value, on the least
   or greatest of moments (also as asked of the database) and on a row's
   value by its place (``row[1].date()``).
3. ``date(moment.year, moment.month, ...)``.
4. In SQL: ``current_date``; ``date()`` or a cast of an ``..._at`` column that
   was not first moved to a zone; ``AT TIME ZONE 'UTC'`` made a date.

Not the product, or no company: ``testing`` kits, connectors (they hold no
database: their days are the provider's), and a column's ``server_default``
(a database cannot know the company; the code that makes the row says the day),
nor a text inside ``OpenWork(...)``: it is also written into a database
function that sees every organisation and has no company.

Run: ``python scripts/company_day.py [root] [--base-root DIR]``. Exit 1 where
it finds one the base tree doesn't have (without a base: any).
"""

from __future__ import annotations

import argparse
import ast
import re
import sys
from collections import Counter
from collections.abc import Iterator
from pathlib import Path

_NOWISH = re.compile(r"(^|_)(now|at|moment|instant|when|stamp)$")
_CLOCKS = frozenset({"utcnow", "_now", "utc_now", "_utcnow"})
_WORLD = frozenset({"UTC", "utc", "_UTC"})
_STORED = re.compile(r"(^|_)at$")
_SQL_DAY = re.compile(
    r"\bCURRENT_DATE\b|_at\)?::date\b|now\(\)::date|AT TIME ZONE 'UTC'\)::date"
)


def _name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Call):
        return _name(node.func)
    if isinstance(node, ast.BoolOp):
        return _name(node.values[-1])
    if isinstance(node, ast.IfExp):
        return _name(node.body)
    return ""


def _clock(node: ast.AST) -> bool | None:
    """Whether ``node`` reads the clock in world time; ``None``: no clock."""
    if not isinstance(node, ast.Call):
        return None
    name = _name(node.func)
    if name in _CLOCKS:
        return True
    if name != "now" or not isinstance(node.func, ast.Attribute):
        return None
    if _name(node.func.value) != "datetime":
        return None
    return not node.args or _name(node.args[0]) in _WORLD


def _world(node: ast.AST, clocks: set[str]) -> bool:
    clock = _clock(node)
    if clock is not None:
        return clock
    if isinstance(node, ast.Call):
        method = _name(node.func)
        if method == "astimezone":
            return bool(node.args) and _name(node.args[0]) in _WORLD
        if method == "replace" and isinstance(node.func, ast.Attribute):
            return _world(node.func.value, clocks)
        return False
    if isinstance(node, ast.BinOp):
        return _world(node.left, clocks)
    name = _name(node)
    return name in clocks or bool(_NOWISH.search(name))


def _written_without_hour(pattern: str) -> bool:
    """A pattern that says a day, a month or a year and no hour."""
    return bool(re.search("%-?[dmyYbBj]", pattern)) and "%H" not in pattern


def _moment(node: ast.AST, clocks: set[str]) -> bool:
    """A moment known by its name where ``_world`` sees only a call."""
    if isinstance(node, ast.Call) and node.args:
        name, said = _name(node.func), node.args[0]
        if name == "fromisoformat":
            while isinstance(said, ast.Call) and _name(said.func) == "str":
                said = said.args[0]
            if isinstance(said, ast.Subscript):
                said = said.slice
            written = said.value if isinstance(said, ast.Constant) else _name(said)
            return bool(_STORED.search(str(written)))
        if name in {"min", "max"} and isinstance(said, ast.GeneratorExp):
            return _world(said.elt, clocks)
    return False


def _asked_moment(node: ast.AST) -> bool:
    """The least or greatest of a stored ``..._at`` column, asked of the database."""
    return any(
        isinstance(x, ast.Call)
        and _name(x.func) in {"min", "max"}
        and isinstance(x.func, ast.Attribute)
        and _name(x.func.value) == "func"
        and x.args
        and _stored_moment(x.args[0])
        for x in ast.walk(node)
    )


def _row_place(node: ast.AST) -> bool:
    """``row[1]``: a value of a row, where ``.date()`` says it is a moment."""
    return isinstance(node, ast.Subscript) and (
        isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, int)
    )


def _calls_timezone(node: ast.AST) -> bool:
    return any(
        isinstance(x, ast.Call) and _name(x.func) == "timezone" for x in ast.walk(node)
    )


def _stored_moment(node: ast.AST) -> bool:
    if _calls_timezone(node):
        return False
    if isinstance(node, ast.Call) and _name(node.func) == "date_trunc":
        return len(node.args) > 1 and _stored_moment(node.args[1])
    return bool(_STORED.search(_name(node)))


def found(tree: ast.Module) -> Iterator[int]:
    """The line numbers of every day taken from world time."""
    nodes = list(ast.walk(tree))
    clocks = {
        target.id
        for node in nodes
        if isinstance(node, ast.Assign) and _clock(node.value)
        for target in node.targets
        if isinstance(target, ast.Name)
    }
    # only for ``.date()``: a date has none, so the name may be shared with one
    asked = {
        target.id
        for node in nodes
        if isinstance(node, ast.Assign) and _asked_moment(node.value)
        for target in node.targets
        if isinstance(target, ast.Name)
    }
    defaults = {
        id(inner)
        for node in nodes
        if isinstance(node, ast.keyword) and node.arg == "server_default"
        for inner in ast.walk(node.value)
    } | {
        id(inner)
        for node in nodes
        if isinstance(node, ast.Call) and _name(node.func) == "OpenWork"
        for inner in ast.walk(node)
    }
    for node in nodes:
        if id(node) in defaults:
            continue
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if _SQL_DAY.search(node.value) and re.search(
                r"(?i)\b(select|where|and|or|<|>)|<=|>=", node.value
            ):
                yield node.lineno
            continue
        if isinstance(node, ast.FormattedValue) and node.format_spec is not None:
            spec = node.format_spec
            pattern = "".join(
                str(part.value)
                for part in getattr(spec, "values", ())
                if isinstance(part, ast.Constant)
            )
            if _written_without_hour(pattern) and _world(node.value, clocks):
                yield node.lineno
            continue
        if not isinstance(node, ast.Call):
            continue
        name = _name(node.func)
        owner = node.func.value if isinstance(node.func, ast.Attribute) else None
        if name == "today" and owner is not None:
            if _name(owner) in {"date", "datetime", "dt"}:
                yield node.lineno
        elif name == "date" and owner is not None and _name(owner) == "func":
            if node.args and _stored_moment(node.args[0]):
                yield node.lineno
        elif name == "date" and owner is not None and not node.args:
            if (
                _world(owner, clocks | asked)
                or _moment(owner, clocks)
                or _row_place(owner)
            ):
                yield node.lineno
        elif name == "date" and owner is None and len(node.args) == 3:
            year = node.args[0]
            if isinstance(year, ast.Attribute) and year.attr == "year":
                if _world(year.value, clocks):
                    yield node.lineno
        elif name == "strftime" and owner is not None and node.args:
            said = node.args[0]
            if (
                isinstance(said, ast.Constant)
                and _written_without_hour(str(said.value))
                and _world(owner, clocks)
            ):
                yield node.lineno
        elif name == "current_date":
            yield node.lineno
        elif name == "cast" and len(node.args) == 2:
            if _name(node.args[1]) == "Date" and _stored_moment(node.args[0]):
                yield node.lineno


def check(root: Path) -> list[str]:
    said: list[str] = []
    for base in [*sorted(root.glob("packages/*/src")), root / "app"]:
        if base.parent.name.startswith("dotmac-connector-"):
            continue
        for path in sorted(base.rglob("*.py")):
            if {"migrations", "testing"} & set(path.parts):
                continue
            source = path.read_text()
            lines = source.splitlines()
            for number in sorted(set(found(ast.parse(source)))):
                where = path.relative_to(root)
                said.append(f"{where}:{number}: {lines[number - 1].strip()}")
    return said


def _without_line(said: str) -> str:
    path, _, rest = said.split(":", 2)
    return f"{path}:{rest}"


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("root", nargs="?", default=Path(__file__).parents[1])
    parser.add_argument("--base-root", help="only what this tree lacks fails")
    args = parser.parse_args(argv[1:])
    said = check(Path(args.root))
    before: Counter[str] = Counter()
    if args.base_root:
        before.update(map(_without_line, check(Path(args.base_root))))
    new = 0
    for line in said:
        known = _without_line(line)
        if before[known]:
            before[known] -= 1
            continue
        new += 1
        print(line)
    print(f"days taken from world time: {len(said)}, new {new}")
    return 1 if new else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
