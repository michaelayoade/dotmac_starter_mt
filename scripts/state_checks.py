#!/usr/bin/env python3
"""What the program can write into a column, against what the database takes.

A state added to a model without a step leaves the table's CHECK refusing it:
the press fails on PostgreSQL alone (D-1914). Here every module's upgrade
steps are turned into SQL offline, no database, and the CHECKs and text
lengths they leave are compared with what the model's choices and defaults,
the declared actions and the literals in the code can write.

A step that asks the database gets an empty answer; one that can't go on
without a real one is counted, and so is each thing that can't be judged.

    python scripts/state_checks.py [root] [--base FILE] [--out FILE] [--all]

Exit 0: none (none new). 1: some. 2: the check didn't complete.
"""

from __future__ import annotations

import argparse
import ast
import enum
import gc
import importlib
import importlib.abc
import importlib.util
import io
import logging
import os
import re
import sys
import typing
import warnings
from collections import Counter
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

ROOT: Final = Path(__file__).resolve().parents[1]
_TOKEN: Final = re.compile(
    r"""\s*(?:(?P<text>'(?:[^']|'')*')|(?P<name>(?:"[^"]+"|[A-Za-z_]\w*)"""
    r"""(?:\.(?:"[^"]+"|[A-Za-z_]\w*))*)|(?P<number>\d+(?:\.\d+)?)"""
    r"""|(?P<sign><>|!=|>=|<=|!~\*?|~\*?|\|\||::|[=<>(),\[\]+\-*/%]))"""
)
_CASTS: Final = re.compile(
    r"::\s*(?:pg_catalog\.)?(?:character varying|text|varchar|bpchar|name)"
    r"(?:\s*\(\d+\))?(?:\s*\[\])?",
    re.I,
)
UNKNOWN: Final = object()


# -- a CHECK, read for one column and one value ------------------------------


class _Read:
    """Three-valued: ``False`` only when the row is surely refused."""

    def __init__(self, expression: str, column: str, value: str) -> None:
        text = _CASTS.sub("", expression)
        self.tokens = [(m.lastgroup, m.group(m.lastgroup)) for m in _tokens(text)]
        self.at = 0
        self.column = column
        self.value = value

    def peek(self) -> str:
        if self.at >= len(self.tokens):
            return ""
        kind, text = self.tokens[self.at]
        return text.upper() if kind == "name" else text

    def take(self) -> tuple[str | None, str]:
        token = self.tokens[self.at]
        self.at += 1
        return token

    def either(self) -> Any:
        said = self.both()
        while self.peek() == "OR":
            self.take()
            other = self.both()
            if said is True or other is True:
                said = True
            elif said is not False or other is not False:
                said = UNKNOWN
        return said

    def both(self) -> Any:
        said = self.negated()
        while self.peek() == "AND":
            self.take()
            other = self.negated()
            if said is False or other is False:
                said = False
            elif said is not True or other is not True:
                said = UNKNOWN
        return said

    def negated(self) -> Any:
        if self.peek() == "NOT":
            self.take()
            said = self.negated()
            return not said if isinstance(said, bool) else UNKNOWN
        return self.compared()

    def compared(self) -> Any:
        left = self.summed()
        sign = self.peek()
        negate = False
        if sign == "NOT":
            self.take()
            negate, sign = True, self.peek()
        if sign == "IN":
            self.take()
            found = _among(left, self.listed())
        elif sign == "IS":
            self.take()
            if self.peek() == "NOT":
                self.take()
                negate = True
            word = self.peek()
            self.take()
            if word == "DISTINCT":
                self.take()  # FROM
                right = self.summed()
                if UNKNOWN in (left, right):
                    return UNKNOWN
                return (left != right) is not negate
            if word != "NULL" or left is UNKNOWN:
                return UNKNOWN
            found = left is None
        elif sign == "BETWEEN":
            self.take()
            self.summed()
            self.take()
            self.summed()
            return UNKNOWN
        elif sign in ("LIKE", "ILIKE", "~", "~*", "!~", "!~*"):
            self.take()
            self.summed()
            return UNKNOWN
        elif sign in ("=", "<>", "!=", "<", ">", "<=", ">="):
            self.take()
            if self.peek() in ("ANY", "ALL"):
                every = self.peek() == "ALL"
                self.take()
                values = self.listed()
                if sign == "=" and not every:
                    return _among(left, values)
                if sign in ("<>", "!=") and every:
                    found = _among(left, values)
                    return not found if isinstance(found, bool) else UNKNOWN
                return UNKNOWN
            right = self.summed()
            if left is UNKNOWN or right is UNKNOWN or None in (left, right):
                return UNKNOWN
            if sign == "=":
                return left == right
            return left != right if sign in ("<>", "!=") else UNKNOWN
        else:
            return left
        if not isinstance(found, bool):
            return UNKNOWN
        return found is not negate

    def summed(self) -> Any:
        said = self.one()
        while self.peek() in ("+", "-", "*", "/", "%", "||"):
            self.take()
            self.one()
            said = UNKNOWN
        return said

    def listed(self) -> list[Any]:
        """``(a, b)``, ``(ARRAY[a, b])`` or ``ARRAY[a, b]``."""
        opened = 0
        while self.peek() in ("(", "ARRAY", "["):
            opened += self.take()[1] in ("(", "[")
        values = [self.summed()]
        while self.peek() == ",":
            self.take()
            values.append(self.summed())
        while opened and self.peek() in (")", "]"):
            self.take()
            opened -= 1
        return values

    def closed(self) -> None:
        deep = 1
        while deep and self.at < len(self.tokens):
            text = self.take()[1]
            deep += (text == "(") - (text == ")")

    def one(self) -> Any:
        kind, text = self.take()
        if kind == "text":
            return text[1:-1].replace("''", "'")
        if kind == "number":
            return UNKNOWN
        if text == "(":
            said = self.either()
            if self.peek() != ")":
                self.closed()
                return UNKNOWN
            self.take()
            return said
        if kind == "name":
            if self.peek() == "(":
                self.take()
                self.closed()
                return UNKNOWN
            if text.upper() == "NULL":
                return None
            if text.upper() in ("TRUE", "FALSE"):
                return text.upper() == "TRUE"
            if text.split(".")[-1].strip('"').lower() == self.column.lower():
                return self.value
        return UNKNOWN


def _tokens(text: str) -> Iterator[re.Match[str]]:
    at = 0
    while match := _TOKEN.match(text, at):
        yield match
        at = match.end()


def _among(left: Any, values: Sequence[Any]) -> Any:
    if left is UNKNOWN or left is None:
        return UNKNOWN
    if left in values:
        return True
    return UNKNOWN if UNKNOWN in values else False


def refuses(expression: str, column: str, value: str) -> bool:
    try:
        return _Read(expression, column, value).either() is False
    except IndexError:
        return False


def mentions(expression: str, column: str) -> bool:
    return any(
        m.lastgroup == "name"
        and m.group("name").split(".")[-1].strip('"').lower() == column.lower()
        for m in _tokens(_CASTS.sub("", expression))
    )


# -- the tables the steps leave ----------------------------------------------


@dataclass
class Table:
    checks: dict[str, str] = field(default_factory=dict)
    columns: set[str] = field(default_factory=set)
    lengths: dict[str, int] = field(default_factory=dict)


def statements(sql: str) -> Iterator[str]:
    """Split on ``;`` outside quotes and ``$tag$`` bodies."""
    pattern = re.compile(r"'(?:[^']|'')*'|\$(\w*)\$.*?\$\1\$|--[^\n]*|;", re.S)
    start = 0
    for match in pattern.finditer(sql):
        if match.group(0) == ";":
            yield sql[start : match.start()].strip()
            start = match.end()
    yield sql[start:].strip()


def _split(body: str) -> list[str]:
    """``a, b(c, d), e`` at its top level."""
    parts, deep, quoted, start = [], 0, False, 0
    for at, char in enumerate(body):
        if char == "'":
            quoted = not quoted
        elif not quoted:
            deep += (char in "([") - (char in ")]")
            if char == "," and not deep:
                parts.append(body[start:at])
                start = at + 1
    parts.append(body[start:])
    return [p.strip() for p in parts if p.strip()]


def _inside(text: str, opening: int) -> tuple[str, int]:
    """The text between ``(`` at ``opening`` and its partner, and its end."""
    deep, quoted = 0, False
    for at in range(opening, len(text)):
        char = text[at]
        if char == "'":
            quoted = not quoted
        elif not quoted:
            deep += (char == "(") - (char == ")")
            if not deep:
                return text[opening + 1 : at], at + 1
    return text[opening + 1 :], len(text)


def _plain(name: str) -> str:
    name = name.replace('"', "").lower()
    return name if "." in name else f"public.{name}"


_LENGTH: Final = re.compile(r"(?:VARCHAR|CHARACTER VARYING|CHAR)\s*\((\d+)\)", re.I)
_NAMED_CHECK: Final = re.compile(r'(?:CONSTRAINT\s+("?\w+"?)\s+)?CHECK\s*\(', re.I)


class Schema:
    def __init__(self) -> None:
        self.tables: dict[str, Table] = {}
        self.unread: list[str] = []
        #: Each step's SQL, for the other questions asked of the same steps.
        self.said: list[tuple[str, str]] = []

    def table(self, name: str) -> Table:
        return self.tables.setdefault(_plain(name), Table())

    def _check(self, table: Table, text: str, of: str, column: str = "") -> None:
        for match in _NAMED_CHECK.finditer(text):
            body, _ = _inside(text, match.end() - 1)
            if match.group(1):
                name = match.group(1).strip('"')
            else:  # as PostgreSQL names it, so a later step can drop it
                stem = "_".join(filter(None, (of, column, "check")))
                name, many = stem, 0
                while name in table.checks:
                    many += 1
                    name = f"{stem}{many}"
            table.checks[name] = body

    def _column(self, table: Table, text: str, of: str) -> None:
        match = re.match(r'("?\w+"?)\s+(.*)', text, re.S)
        if not match:
            return
        column, rest = match.group(1).strip('"').lower(), match.group(2)
        table.columns.add(column)
        if found := _LENGTH.match(rest):
            table.lengths[column] = int(found.group(1))
        self._check(table, rest, of, column)

    def read(self, sql: str, where: str) -> None:
        self.said.append((where, sql))
        for statement in statements(sql):
            text = re.sub(r"--[^\n]*", "", statement).strip()
            if not text:
                continue
            upper = text[:40].upper()
            if upper.startswith("DO"):
                self._block(text, where)
            elif re.match(r"CREATE\s+(?:UNLOGGED\s+)?TABLE", text, re.I):
                self._create(text)
            elif upper.startswith("ALTER TABLE"):
                self._alter(text)
            elif upper.startswith("DROP TABLE"):
                for name in re.findall(r'[\w".]+\.[\w"]+', text):
                    self.tables.pop(_plain(name), None)

    def _block(self, text: str, where: str) -> None:
        if "CHECK" not in text.upper() and "VARCHAR" not in text.upper():
            return
        if "%I" in text or "%s" in text.lower() or "format(" in text.lower():
            self.unread.append(f"{where}: a DO block builds its statement")
            return
        for found in re.finditer(r"ALTER TABLE[^;]+", text, re.I):
            self._alter(found.group(0))

    def _create(self, text: str) -> None:
        head = re.match(
            r'CREATE\s+(?:UNLOGGED\s+)?TABLE\s+(?:IF NOT EXISTS\s+)?([\w".]+)\s*\(',
            text,
            re.I,
        )
        if not head:
            return
        table = self.table(head.group(1))
        of = _plain(head.group(1)).split(".")[1]
        body, _ = _inside(text, head.end() - 1)
        for part in _split(body):
            if re.match(r"(CONSTRAINT|CHECK)\b", part, re.I):
                self._check(table, part, of)
            elif not re.match(r"(PRIMARY|FOREIGN|UNIQUE|EXCLUDE|LIKE)\b", part, re.I):
                self._column(table, part, of)

    def _alter(self, text: str) -> None:
        head = re.match(
            r'ALTER TABLE\s+(?:IF EXISTS\s+)?(?:ONLY\s+)?([\w".]+)\s+(.*)',
            text,
            re.I | re.S,
        )
        if not head:
            return
        name = _plain(head.group(1))
        table = self.table(name)
        for action in _split(head.group(2)):
            if match := re.match(r"RENAME TO\s+([\w\"]+)", action, re.I):
                new = name.split(".")[0] + "." + match.group(1).strip('"').lower()
                self.tables[new] = self.tables.pop(name)
            elif match := re.match(
                r"RENAME CONSTRAINT\s+(\S+)\s+TO\s+(\S+)", action, re.I
            ):
                old, new = (g.strip('"') for g in match.groups())
                if old in table.checks:
                    table.checks[new] = table.checks.pop(old)
            elif match := re.match(
                r"RENAME(?: COLUMN)?\s+(\S+)\s+TO\s+(\S+)", action, re.I
            ):
                old, new = (g.strip('"').lower() for g in match.groups())
                if old in table.lengths:
                    table.lengths[new] = table.lengths.pop(old)
                for key, body in table.checks.items():
                    table.checks[key] = re.sub(rf"\b{old}\b", new, body)
            elif match := re.match(
                r"DROP CONSTRAINT\s+(?:IF EXISTS\s+)?(\S+)", action, re.I
            ):
                table.checks.pop(match.group(1).strip('"'), None)
            elif match := re.match(
                r"DROP(?: COLUMN)?\s+(?:IF EXISTS\s+)?(\S+)", action, re.I
            ):
                column = match.group(1).strip('"').lower()
                table.lengths.pop(column, None)
                for key in [k for k, b in table.checks.items() if mentions(b, column)]:
                    del table.checks[key]
            elif match := re.match(
                r"ALTER(?: COLUMN)?\s+(\S+)\s+(?:SET DATA )?TYPE\s+(.*)",
                action,
                re.I | re.S,
            ):
                column = match.group(1).strip('"').lower()
                table.lengths.pop(column, None)
                if found := _LENGTH.match(match.group(2)):
                    table.lengths[column] = int(found.group(1))
            elif re.match(r"ADD\s+(CONSTRAINT|CHECK)\b", action, re.I):
                self._check(table, action, name.split(".")[1])
            elif match := re.match(
                r"ADD(?: COLUMN)?\s+(?:IF NOT EXISTS\s+)?(.*)", action, re.I | re.S
            ):
                if not re.match(r"(PRIMARY|FOREIGN|UNIQUE|EXCLUDE)\b", match[1], re.I):
                    self._column(table, match.group(1), name.split(".")[1])


# -- the steps, offline -------------------------------------------------------


class _Nothing:
    """What a database says to a step when there is none."""

    rowcount = 0

    def __iter__(self) -> Iterator[Any]:
        return iter(())

    def __bool__(self) -> bool:
        return False

    def scalar(self) -> None:
        return None

    scalar_one_or_none = first = one_or_none = one = fetchone = scalar

    def scalar_one(self) -> int:
        return 0

    def all(self) -> list[Any]:
        return []

    fetchall = all

    def scalars(self, *_: Any) -> _Nothing:
        return self

    mappings = unique = scalars


class _Answer(_Nothing):
    """One value: what the steps before this one tell already."""

    def __init__(self, value: Any) -> None:
        self.value = value

    def scalar(self) -> Any:
        return self.value

    scalar_one_or_none = scalar_one = scalar


class _Connection:
    def __init__(self, impl: Any, mock: Any, made: Schema) -> None:
        self.made = made
        self.impl = impl
        self.mock = mock
        self.dialect = impl.dialect

    def execute(self, statement: Any, *args: Any, **kwargs: Any) -> _Nothing:
        try:
            sql = str(
                statement
                if isinstance(statement, str)
                else statement.compile(
                    dialect=self.dialect, compile_kwargs={"literal_binds": True}
                )
            )
        except Exception:  # a value that can't be written into the text
            sql = str(statement)
        if re.match(r"\s*SHOW transaction_isolation\b", sql, re.I):
            return _Answer("read committed")  # as `alembic/env.py` opens it
        self.impl.static_output(sql + ";")
        named = args[0].get("name") if args and isinstance(args[0], dict) else None
        if named and re.search(r"\bpg_class\b.*relkind = 'r'", sql, re.I | re.S):
            there = self.made.tables.get(_plain(f"public.{named}"))
            return _Answer(1 if there is not None and there.columns else None)
        return _Nothing()

    exec_driver_sql = execute

    def scalar(self, statement: Any, *args: Any, **kwargs: Any) -> None:
        self.execute(statement)

    def scalars(self, statement: Any, *args: Any, **kwargs: Any) -> _Nothing:
        return self.execute(statement)

    def execution_options(self, **_: Any) -> _Connection:
        return self

    def __getattr__(self, name: str) -> Any:
        return getattr(self.mock, name)


def _chain(files: Sequence[Path]) -> list[Path]:
    """One folder's steps, each after the one it says it follows."""
    said: dict[str, tuple[Path, tuple[str, ...]]] = {}
    for path in files:
        found: dict[str, Any] = {}
        for node in ast.parse(path.read_text(encoding="utf-8")).body:
            if isinstance(node, ast.Assign | ast.AnnAssign) and node.value:
                targets = (
                    node.targets if isinstance(node, ast.Assign) else [node.target]
                )
                for target in targets:
                    if getattr(target, "id", "") in ("revision", "down_revision"):
                        try:
                            found[target.id] = ast.literal_eval(node.value)
                        except ValueError:
                            found[target.id] = None
        if "revision" in found:
            before = found.get("down_revision") or ()
            before = (before,) if isinstance(before, str) else tuple(before)
            said[found["revision"]] = (path, before)
    ordered: list[Path] = []
    seen: set[str] = set()

    def visit(revision: str) -> None:
        if revision in seen or revision not in said:
            return
        seen.add(revision)
        path, before = said[revision]
        for each in before:
            visit(each)
        ordered.append(path)

    for revision in sorted(said):
        visit(revision)
    return ordered


def _module_name(source: Path, path: Path) -> str:
    parts = list(path.relative_to(source).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _import(root: Path, path: Path) -> Any:
    relative = path.relative_to(root)
    if relative.parts[0] == "packages":
        return importlib.import_module(
            _module_name(root / Path(*relative.parts[:3]), path)
        )
    name = "_step_" + path.stem
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def database(root: Path) -> tuple[Schema, list[str]]:
    """The tables after every step; and the steps that didn't run to the end."""
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy.inspection import _inspects

    _stand_in_compiled()
    from dotmac_kernel import planes, prerequisites
    from dotmac_kernel.migrations import verify

    # Every effect is taken as there and every module's two planes as installed:
    # the tables of either are tables a database can have. The order is each
    # folder's own.
    verify.require_prerequisites = lambda *a, **k: None
    prerequisites.require_prerequisites = verify.require_prerequisites
    from app.migration_bindings import ASSEMBLY_PREREQUISITE_BINDINGS

    prerequisites.install_prerequisite_bindings(ASSEMBLY_PREREQUISITE_BINDINGS)
    prerequisites.resolve_depends_on = lambda *a, **k: ()
    both = frozenset(planes.ModulePlane)
    planes.selected_module_planes = lambda module: both
    _give_rights_catalogue()
    schema = Schema()
    _inspects(_Connection)(lambda _: _Inspector(schema))
    folders = [
        root / "packages/dotmac-kernel/src/dotmac_kernel/migrations/versions",
        root / "alembic/versions",
    ]
    folders += sorted(
        p for p in root.glob("packages/*/src/*/migrations/versions") if p not in folders
    )
    folders += sorted(p for p in root.glob("app/**/versions") if p.is_dir())
    stopped: list[str] = []
    for folder in folders:
        for path in _chain(sorted(folder.glob("*.py"))):
            where = str(path.relative_to(root))
            buffer = io.StringIO()
            try:
                module = _import(root, path)
                context = MigrationContext.configure(
                    dialect_name="postgresql",
                    opts={"as_sql": True, "output_buffer": buffer},
                )
                impl = context.impl
                impl.connection = _Connection(impl, impl.connection, schema)
                with Operations.context(context):
                    module.upgrade()
            except Exception as fault:  # counted and said
                stopped.append(f"{where}: {type(fault).__name__}: {str(fault)[:150]}")
            schema.read(buffer.getvalue(), where)
    return schema, stopped


def _give_rights_catalogue() -> None:
    """A step that copies rights reads them as ``alembic/env.py`` gives them."""
    from alembic.config import Config
    from dotmac_kernel.permission_provisioning import catalogue_of_assembly

    from alembic import context
    from app.assembly import assembly

    config = Config()
    config.attributes["dotmac_permissions"] = catalogue_of_assembly(assembly)
    context.config = config


class _Inspector:
    """What the steps so far have made, for a step that looks."""

    def __init__(self, schema: Schema) -> None:
        self.made = schema

    def _table(self, name: str, schema: str | None) -> Table | None:
        return self.made.tables.get(_plain(f"{schema or 'public'}.{name}"))

    def has_table(self, name: str, schema: str | None = None, **_: Any) -> bool:
        return self._table(name, schema) is not None

    def get_columns(
        self, name: str, schema: str | None = None, **_: Any
    ) -> list[dict[str, Any]]:
        import sqlalchemy as sa

        table = self._table(name, schema)
        if table is None:
            return []
        return [
            {"name": c, "type": sa.String(table.lengths.get(c)), "nullable": True}
            for c in sorted(table.columns)
        ]

    def get_check_constraints(
        self, name: str, schema: str | None = None, **_: Any
    ) -> list[dict[str, str]]:
        table = self._table(name, schema)
        checks = table.checks if table else {}
        return [{"name": n, "sqltext": b} for n, b in checks.items()]

    def get_pk_constraint(self, *_: Any, **__: Any) -> dict[str, Any]:
        return {"name": None, "constrained_columns": []}

    def get_foreign_keys(self, *_: Any, **__: Any) -> list[Any]:
        return []

    get_indexes = get_unique_constraints = get_foreign_keys


def _stand_in_compiled() -> None:
    """Compiled parts aren't built here; nothing of them is called."""
    from unittest.mock import MagicMock

    class _Native(importlib.abc.MetaPathFinder, importlib.abc.Loader):
        def find_spec(self, name: str, path: Any = None, target: Any = None) -> Any:
            if name.startswith("dotmac_") and name.endswith("._native"):
                return importlib.util.spec_from_loader(name, self)
            return None

        def create_module(self, spec: Any) -> Any:
            return MagicMock(__spec__=spec, __name__=spec.name, __path__=[])

        def exec_module(self, module: Any) -> None:
            pass

    sys.meta_path.insert(0, _Native())


# -- what the program writes --------------------------------------------------


@dataclass
class Model:
    """``(table, column) -> value -> where it is said``; and model lengths."""

    values: dict[tuple[str, str], dict[str, str]] = field(default_factory=dict)
    classes: dict[str, set[str]] = field(default_factory=dict)  # class -> tables
    packages: dict[str, set[str]] = field(default_factory=dict)  # table -> packages
    unimported: list[str] = field(default_factory=list)

    def says(self, table: str, column: str, value: Any, by: str) -> None:
        if isinstance(value, enum.Enum):
            value = value.value
        if isinstance(value, str):
            self.values.setdefault((table, column.lower()), {}).setdefault(value, by)


def _enum_of(annotation: Any) -> Iterable[Any]:
    for each in (annotation, *typing.get_args(annotation)):
        if isinstance(each, type) and issubclass(each, enum.Enum):
            yield from (m.value for m in each)
        elif typing.get_origin(each) is typing.Literal:
            yield from typing.get_args(each)
        elif each is not annotation:
            yield from _enum_of(each)


def program(root: Path) -> Model:
    import sqlalchemy as sa
    from sqlalchemy.orm import Mapper

    model = Model()
    paths = [
        (source, path)
        for source in sorted((root / "packages").glob("*/src"))
        for path in sorted(source.rglob("*.py"))
        if "migrations" not in path.parts and path.name != "__main__.py"
    ]
    paths += [
        (root, p)
        for p in sorted((root / "app").rglob("*.py"))
        if p.name not in ("main.py", "start.py")  # they build an app
    ]
    for source, path in paths:
        text = path.read_text(encoding="utf-8")
        if not re.search(r"__tablename__|\bTable\(|record_actions|record_kind", text):
            continue
        try:
            importlib.import_module(_module_name(source, path))
        except Exception as fault:  # counted and said
            model.unimported.append(f"{path.relative_to(root)}: {type(fault).__name__}")
    for table in [o for o in gc.get_objects() if isinstance(o, sa.Table)]:
        name = _plain(f"{table.schema or 'public'}.{table.name}")
        for column in table.columns:
            if isinstance(column.type, sa.Enum):
                for value in column.type.enums:
                    model.says(name, column.name, value, "the column's enum")
            default = column.default
            if default is not None and getattr(default, "is_scalar", False):
                model.says(name, column.name, default.arg, "the column's default")
            server = getattr(column.server_default, "arg", None)
            if server is not None:
                said = str(getattr(server, "text", server)).split("::")[0]
                if isinstance(server, str) or said[:1] == said[-1:] == "'":
                    said = said.strip("'")
                    model.says(name, column.name, said, "the server default")
    for mapper in [o for o in gc.get_objects() if isinstance(o, Mapper)]:
        cls, table = mapper.class_, mapper.local_table
        if not isinstance(table, sa.Table):
            continue
        name = _plain(f"{table.schema or 'public'}.{table.name}")
        model.classes.setdefault(cls.__name__, set()).add(name)
        model.packages.setdefault(name, set()).add(cls.__module__.split(".")[0])
        try:
            hints = typing.get_type_hints(cls)
        except Exception:
            hints = {}
        for attribute in mapper.column_attrs:
            for value in _enum_of(hints.get(attribute.key)):
                column = attribute.columns[0].name
                model.says(name, column, value, f"{cls.__name__}'s annotation")
    _movers(model)
    return model


def _movers(model: Model) -> None:
    """What declared actions move a status to, and the offered choices."""
    try:
        from dotmac_kernel.doctype import choices_of
        from dotmac_kernel.record_actions import kinds_by_table
    except ImportError:
        model.unimported.append("the declared kinds can't be asked for")
        return
    for kind, record in kinds_by_table().values():
        table = record.__table__
        name = _plain(f"{table.schema or 'public'}.{table.name}")
        for column, choices in choices_of(table).items():
            for value in choices:
                model.says(name, column, value, f"{kind.code}'s choices")
        lifecycle = getattr(kind, "lifecycle", None)
        if lifecycle is None:
            continue
        for action in (*kind.record_actions, *getattr(kind, "acts", ())):
            if getattr(action, "to", ""):
                by = f"action {kind.code}.{action.code}"
                model.says(name, lifecycle.column, action.to, by)


@dataclass(frozen=True)
class Literal:
    package: str
    owner: str  # the class constructed, or ""
    column: str
    value: str
    where: str


def literals(root: Path) -> list[Literal]:
    """``Model(state="x")`` and ``row.state = "x"`` in the code."""
    found = []
    for path in [
        *sorted(root.glob("packages/*/src/**/*.py")),
        *sorted(root.glob("app/**/*.py")),
    ]:
        if "migrations" in path.parts:
            continue
        relative = path.relative_to(root)
        package = (
            relative.parts[3] if relative.parts[0] == "packages" else relative.parts[0]
        )
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            given: list[tuple[str, str, ast.expr]] = []
            if isinstance(node, ast.Call):
                owner = getattr(node.func, "id", getattr(node.func, "attr", ""))
                given = [(owner, k.arg, k.value) for k in node.keywords if k.arg]
            elif isinstance(node, ast.Assign):
                given = [
                    ("", t.attr, node.value)
                    for t in node.targets
                    if isinstance(t, ast.Attribute)
                ]
            for owner, column, value in given:
                if isinstance(value, ast.Constant) and isinstance(value.value, str):
                    where = f"{relative}:{node.lineno}"
                    found.append(
                        Literal(package, owner, column.lower(), value.value, where)
                    )
    return found


# -- the two against each other ----------------------------------------------


@dataclass
class Judged:
    findings: list[str] = field(default_factory=list)
    counts: Counter[str] = field(default_factory=Counter)
    said: list[str] = field(default_factory=list)


def _bad(table: Table, column: str, value: str) -> str:
    for name, body in sorted(table.checks.items()):
        if mentions(body, column) and refuses(body, column, value):
            return f"CHECK {name} refuses it"
    length = table.lengths.get(column)
    if length is not None and len(value) > length:
        return f"the column holds {length} characters, the value has {len(value)}"
    return ""


def judge(schema: Schema, model: Model, written: Sequence[Literal]) -> Judged:
    out = Judged()
    for (name, column), values in sorted(model.values.items()):
        table = schema.tables.get(name)
        if table is None:
            out.counts["columns with choices whose table no step made"] += 1
            out.said.append(f"not judged: {name}.{column}: no step made the table")
            continue
        out.counts["columns judged"] += 1
        out.counts["values judged"] += len(values)
        for value, by in sorted(values.items()):
            if why := _bad(table, column, value):
                out.findings.append(f"{name}.{column}: '{value}' ({by}): {why}")
        for body in table.checks.values():
            if not mentions(body, column):
                continue
            allowed = set(re.findall(r"'((?:[^']|'')*)'", _CASTS.sub("", body)))
            if allowed and all(not refuses(body, column, v) for v in allowed):
                out.counts["allowed values nobody is seen to write"] += len(
                    allowed - set(values)
                )
    listed = {
        (name, column)
        for name, table in schema.tables.items()
        for column in table.columns
        if any(mentions(body, column) and "'" in body for body in table.checks.values())
    }
    out.counts["columns with a list in the database and none in the model"] += len(
        listed - set(model.values)
    )
    for literal in written:
        tables = model.classes.get(literal.owner)
        if literal.owner and tables is None:
            continue  # not a model's own constructor
        if tables is None:  # an assignment: whose row it is isn't known
            tables = {
                name
                for name, table in schema.tables.items()
                if literal.column in table.columns
                and literal.package in model.packages.get(name, set())
            }
        whys = [
            (name, _bad(schema.tables[name], literal.column, literal.value))
            for name in sorted(tables)
            if name in schema.tables
        ]
        if not whys:
            continue
        out.counts["literals judged"] += 1
        if all(why for _, why in whys):
            name, why = whys[0]
            out.findings.append(
                f"{name}.{literal.column}: '{literal.value}' "
                f"({literal.where.rsplit(':', 1)[0]}): {why}"
            )
    out.findings = sorted(set(out.findings))
    return out


def _between_companies(schema: Schema) -> tuple[list[str], list[str], list[str]]:
    """What the same steps leave standing between two companies
    (``company_apart``), what couldn't be read of it, and the tables of a plane
    the application didn't choose."""
    from scripts.company_apart import Company, findings

    company = Company()
    for where, sql in schema.said:
        company.read(sql, where)
    try:
        from dotmac_kernel.models import Base
        from dotmac_kernel.namespaces import NamespaceRegistry

        from tests.reference_app.composition import full_assembly
        from tests.test_self_composed_isolation import KNOWN_CATALOG_VIOLATIONS

        spec = full_assembly()
        # after it: these lists are made of the models that are loaded
        from tests import test_rls_catalog as host

        registry = NamespaceRegistry.from_manifests(
            spec.modules, module_planes=spec.module_planes
        )
    except Exception as fault:  # never a finding: the base would cancel it
        raise RuntimeError(f"companies apart: {type(fault).__name__}: {fault}") from (
            fault
        )
    found = findings(
        company,
        {
            name: (
                registry.expected_tables(name),
                registry.declared_platform_tables(name),
            )
            for name in registry.module_schemas()
        },
        readable=host._PLATFORM_READABLE,
        private=host._PLATFORM_PRIVATE | host._INFRA_TABLES,
        both_scopes=host._SPLIT_POLICY_EXCEPTIONS,
        known=KNOWN_CATALOG_VIOLATIONS,
        models={t.name for t in Base.metadata.tables.values() if t.schema is None},
    )
    said = [f"companies apart: {line}" for line in found]
    return said, company.unread, company.unplaced


def check(root: Path) -> Judged:
    _stand_in_compiled()
    written = literals(root)
    model = program(root)
    schema, stopped = database(root)
    if not schema.tables or not model.values:
        raise RuntimeError("no table or no choice was found")
    out = judge(schema, model, written)
    out.counts["steps that stopped without a database"] = len(stopped)
    out.counts["statements built while running"] = len(schema.unread)
    out.counts["modules that didn't import"] = len(model.unimported)
    between, unread, unplaced = _between_companies(schema)
    out.findings = sorted({*out.findings, *between})
    out.counts["rights or row security built while running"] = len(unread)
    out.counts["tables not judged between companies"] = len(unplaced)
    out.said += [f"not judged between companies: {name}" for name in unplaced]
    out.said += [f"not read: {s}" for s in unread]
    out.said += [f"stopped: {s}" for s in stopped]
    out.said += [f"not read: {s}" for s in schema.unread]
    out.said += [f"not imported: {s}" for s in model.unimported]
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("root", nargs="?", type=Path, default=ROOT)
    parser.add_argument("--base", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--all", action="store_true", help="name what isn't judged")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    # this tree last: a base tree of only its product is judged by these lists
    sources = map(str, sorted((root / "packages").glob("*/src")))
    sys.path[:0] = [str(root), *sources, str(ROOT)]
    sys.dont_write_bytecode = True
    logging.disable(logging.CRITICAL)
    warnings.simplefilter("ignore")
    os.environ.setdefault("DATABASE_URL", "postgresql+psycopg://x:x@localhost:1/x")
    os.environ.pop("DOTMAC_MIGRATION_BINDINGS", None)
    try:
        base = None
        if args.base is not None:
            base = args.base.read_text(encoding="utf-8").splitlines()
        judged = check(root)
        if args.out is not None:
            args.out.write_text("".join(f"{f}\n" for f in judged.findings), "utf-8")
    except (RuntimeError, OSError, SyntaxError) as fault:
        print(f"state checks: NOT checked: {fault}")
        return 2
    shown = judged.findings
    if base is not None:
        shown = sorted((Counter(shown) - Counter(base)).elements())
    if args.all:
        for line in judged.said:
            print(line)
    for finding in shown:
        print(f"REFUSED {finding}")
    for what, many in sorted(judged.counts.items()):
        print(f"{what}: {many}")
    total = len(judged.findings)
    counted = f"{total}" if base is None else f"{total}, new {len(shown)}"
    print(f"values the database refuses: {counted}")
    return 1 if shown else 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
