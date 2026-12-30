#!/usr/bin/env python3
"""A step's SQL text that the database would not get as it is written.

SQLAlchemy reads ``:name`` in a text as a parameter, also between quotes in a
function's body; with nobody giving it, the step stops on every database
(D-2085, D-2090), and an empty one may never reach it. Here every upgrade step
of every package runs, way up and way down, against a stand-in: no database, no
connection. Each text that goes through ``op.execute``, ``sa.text`` or
``connection.execute`` is compiled for PostgreSQL and then read by psycopg's own
placeholder parser; ``exec_driver_sql`` goes to that parser alone. Found: a
parameter nobody gives, and a text that comes out different from what was
written (an eaten ``%`` or backslash, a placeholder the driver refuses).

The steps run six times: a stand-in that answers "nothing", one that answers
"yes" with one row, one with a row and no "yes", each plane alone, and one that
answers "yes" to the first question a step asks and "no" to the rest, as a
database may.

Not read, and a finding: a step that is not loaded, a text that is not compiled,
and a step whose upgrade ran through in no run. A step that needs data says so
itself: ``OFFLINE_ANSWERS``, a fragment of a question to the rows that answer
it, used in the sixth run; a fragment nobody asks, or an upgrade that stops even
so, is a finding. A statement no run reached, a downgrade that stopped and a
text built but never sent are named and counted and do not fail the check.
There is no list of exceptions.

    python scripts/step_text.py [root]

Exit 0: nothing found. 1: something found. 2: nothing could be checked.
"""

from __future__ import annotations

import argparse
import ast
import contextlib
import importlib.util
import io
import logging
import os
import re
import sys
import warnings
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any, Final

ROOT: Final = Path(__file__).resolve().parents[1]
_BOTH: Final = ("platform", "tenant")
#: (planes installed, a scalar answers "yes", a list of rows holds one row).
_PASSES: Final = (
    (_BOTH, False, False),
    (_BOTH, True, True),
    (_BOTH, False, True),  # past a guard, into a loop over rows
    (("tenant",), False, False),
    (("platform",), False, False),
    (_BOTH, False, False),  # the last: see `_ASKING`
)
#: The pass in which a step's first question is answered "yes", all after it
#: "no", a single row of counts is all zeros, the isolation is the usual one and
#: a step's own ``OFFLINE_ANSWERS`` are given.
_ASKING: Final = len(_PASSES) - 1


def _offline() -> Any:
    """``state_checks.py`` beside this file: its offline parts are used here."""
    path = Path(__file__).resolve().with_name("state_checks.py")
    spec = importlib.util.spec_from_file_location("_state_checks", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class Looked:
    """What has been read, found and left."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.found: dict[tuple[str, int, str], str] = {}
        self.statements: set[tuple[str, int, str]] = set()
        self.reached: dict[str, set[int]] = {}
        self.built: dict[int, tuple[str, int]] = {}
        self.sent: set[int] = set()
        self.written: dict[int, str] = {}
        self.given: frozenset[str] = frozenset()
        self.unread: set[str] = set()
        self.stopped: set[str] = set()
        self.ran: set[str] = set()  # upgrades that ran through at least once
        self.asked: set[str] = set()  # fragments of a step's answers, asked

    def stack(self) -> list[tuple[str, int]]:
        """The step files on the call stack, nearest first."""
        out = []
        frame = sys._getframe(1)
        while frame is not None:
            name = frame.f_code.co_filename
            if "/versions/" in name and name.startswith(f"{self.root}/"):
                out.append((name[len(str(self.root)) + 1 :], frame.f_lineno))
            frame = frame.f_back  # type: ignore[assignment]
        return out

    def reach(self) -> tuple[str, int]:
        stack = self.stack()
        for where, line in stack:
            self.reached.setdefault(where, set()).add(line)
        return stack[0] if stack else ("(no step file)", 0)

    def report(self, name: str, what: str) -> None:
        """At the line of the text that names it, else where it was sent."""
        where, line = self.reach()
        if name and (self.root / where).is_file():
            written = re.compile(rf"(?<![:\w\\]):{re.escape(name)}(?!\w)")
            lines = (self.root / where).read_text(encoding="utf-8").splitlines()
            line = next(
                (
                    at
                    for at, text in enumerate(lines, 1)
                    if written.search(text) and not text.lstrip().startswith("#")
                ),
                line,
            )
        self.found.setdefault((where, line, name or what), what)


def _hooks(looked: Looked) -> None:
    """Every ``sa.text``: where it was built, and what its compiling asks for."""
    from sqlalchemy.sql.compiler import BIND_PARAMS, SQLCompiler
    from sqlalchemy.sql.elements import TextClause

    build, compile_text = TextClause.__init__, SQLCompiler.visit_textclause

    def built(self: Any, text: str) -> None:
        build(self, text)
        mark = len(looked.written) + 1
        self._step_text = mark  # a copy made by bindparams() keeps it
        looked.written[mark] = text
        if stack := looked.stack():
            looked.built[mark] = stack[0]
            looked.reach()

    def compiled(self: Any, textclause: Any, *args: Any, **kwargs: Any) -> str:
        looked.sent.add(getattr(textclause, "_step_text", 0))
        # The compiler's own pattern, not ``_bindparams``: that one also lists
        # ``space`` of ``[[:space:]]``, which the compiler leaves alone.
        for name in BIND_PARAMS.findall(textclause.text):
            bind = textclause._bindparams.get(name)
            if (bind is None or bind.required) and name not in looked.given:
                looked.report(name, f"parameter :{name} is asked for and nobody gives")
        return compile_text(self, textclause, *args, **kwargs)

    TextClause.__init__ = built  # type: ignore[method-assign]
    SQLCompiler.visit_textclause = compiled  # type: ignore[method-assign]


def _difference(written: str, got: str) -> str:
    at = next(
        (i for i, (a, b) in enumerate(zip(written, got, strict=False)) if a != b),
        min(len(written), len(got)),
    )
    near = slice(max(0, at - 20), at + 20)
    return (
        "the database gets another text: "
        f"written {written[near]!r}, sent {got[near]!r}"
    )


def _driver(looked: Looked, sql: str, parameters: Any, written: str | None) -> None:
    """What psycopg makes of ``sql``; ``written`` is compared where given."""
    from psycopg._queries import PostgresQuery
    from psycopg.adapt import Transformer

    query = PostgresQuery(Transformer())
    try:
        query.convert(sql, parameters)
    except Exception as fault:  # the driver refuses it: the step would stop
        looked.report("", f"the driver refuses the text: {str(fault)[:150]}")
        return
    got = query.query.decode("utf-8")
    if written is not None and got != written:
        looked.report("", _difference(written, got))


def _send(looked: Looked, dialect: Any, statement: Any, parameters: Any) -> str:
    """One statement as ``execute`` takes it; the SQL it becomes."""
    import sqlalchemy as sa
    from sqlalchemy.sql.compiler import BIND_PARAMS
    from sqlalchemy.sql.elements import TextClause

    where, line = looked.reach()
    if isinstance(statement, str):
        statement = sa.text(statement)
    rows = parameters if isinstance(parameters, list | tuple) else [parameters]
    looked.given = frozenset(
        str(key) for row in rows if isinstance(row, Mapping) for key in row
    )
    try:
        compiled = statement.compile(dialect=dialect)
        sql = str(compiled)
    except Exception as fault:
        looked.unread.add(
            f"{where}:{line}: not compiled: {type(fault).__name__}: {str(fault)[:120]}"
        )
        return ""
    finally:
        looked.given = frozenset()
    looked.statements.add((where, line, sql))
    if isinstance(statement, TextClause) and not BIND_PARAMS.search(statement.text):
        original = looked.written.get(getattr(statement, "_step_text", 0))
        if original is not None:
            _driver(looked, sql, {}, original.replace("\\:", ":"))
    return sql


class _Zeros:
    """One row of counts, all zero: ``.one()`` of a real database is a row."""

    def __getitem__(self, _: Any) -> int:
        return 0

    def __iter__(self) -> Iterator[int]:
        return iter(())  # without it, ``any(row)`` would count for ever


def _connection(
    offline: Any,
    looked: Looked,
    yes: bool,
    rows: bool,
    asking: bool = False,
    answers: Mapping[str, list[Any]] | None = None,
) -> type:
    class Given(offline._Nothing):  # type: ignore[name-defined, misc]
        """A step's own rows."""

        def __init__(self, found: list[Any]) -> None:
            self.found = found

        def scalar(self) -> Any:
            return self.found[0] if self.found else None

        scalar_one_or_none = first = one_or_none = one = fetchone = scalar_one = scalar

        def __bool__(self) -> bool:
            return bool(self.found)

        def __iter__(self) -> Iterator[Any]:
            return iter(self.found)

        def all(self) -> list[Any]:
            return list(self.found)

        fetchall = all

    class Answer(offline._Nothing):  # type: ignore[name-defined, misc]
        def __init__(self, yes: bool = yes) -> None:
            self.yes = yes

        def scalar(self) -> Any:
            return 1 if self.yes else None

        scalar_one_or_none = scalar

        def first(self) -> Any:
            return (1,) if self.yes else None

        one_or_none = fetchone = first

        def one(self) -> Any:
            return _Zeros() if asking and not self.yes else self.first()

        def scalar_one(self) -> int:
            return int(self.yes)

        def __bool__(self) -> bool:
            return self.yes

        def __iter__(self) -> Iterator[Any]:
            return iter([(1,)] if rows else [])

        def all(self) -> list[Any]:
            return list(self)

        fetchall = all

    class Connection:
        def __init__(self, impl: Any, mock: Any) -> None:
            self.impl = impl
            self.mock = mock
            self.dialect = impl.dialect
            self.asked_yet = False

        def answer(self, sql: str) -> Any:
            if not asking:
                return Answer()
            for fragment, found in (answers or {}).items():
                if fragment in sql:
                    looked.asked.add(fragment)
                    return Given(found)
            head = sql.lstrip().upper()
            if head.startswith("SHOW TRANSACTION_ISOLATION"):
                return Given(["read committed"])
            if not head.startswith(("SELECT", "WITH")):
                return Answer(False)
            # once only: a step that loops until nothing is left must end
            first, self.asked_yet = not self.asked_yet, True
            return Answer(first)

        def execute(
            self, statement: Any, parameters: Any = None, *_: Any, **kw: Any
        ) -> Any:
            sql = _send(looked, self.dialect, statement, parameters or kw or None)
            self.impl.static_output(sql + ";")
            return self.answer(sql)

        def exec_driver_sql(
            self, statement: str, parameters: Any = None, *_: Any, **__: Any
        ) -> Any:
            where, line = looked.reach()
            looked.statements.add((where, line, statement))
            written = None if parameters else statement
            _driver(
                looked, statement, () if parameters is None else parameters, written
            )
            self.impl.static_output(statement + ";")
            return self.answer(statement)

        def scalar(self, statement: Any, *args: Any, **kwargs: Any) -> Any:
            return self.execute(statement, *args, **kwargs).scalar()

        scalars = execute

        def execution_options(self, **_: Any) -> Connection:
            return self

        def __getattr__(self, name: str) -> Any:
            return getattr(self.mock, name)

    return Connection


def _inspector(offline: Any, schema: Any) -> Any:
    class Inspector(offline._Inspector):  # type: ignore[name-defined, misc]
        @contextlib.contextmanager
        def _inspection_context(self) -> Iterator[Any]:
            yield self

        def reflect_table(self, table: Any, *_: Any, **__: Any) -> None:
            import sqlalchemy as sa

            for column in self.get_columns(table.name, table.schema):
                table.append_column(sa.Column(column["name"], column["type"]))
            # what the running step added: the schema learns it when it ends
            added = rf"ALTER TABLE {table.fullname} ADD COLUMN (\w+)"
            for name in re.findall(added, self.so_far.getvalue()):
                if name not in table.c:
                    table.append_column(sa.Column(name, sa.String()))

    return Inspector(schema)


def _folders(root: Path) -> list[Path]:
    first = [
        root / "packages/dotmac-kernel/src/dotmac_kernel/migrations/versions",
        root / "alembic/versions",
    ]
    rest = sorted(root.glob("packages/*/src/*/migrations/versions"))
    for top in ("app", "example_control"):
        rest += sorted(p for p in root.glob(f"{top}/**/versions") if p.is_dir())
    return [p for p in dict.fromkeys([*first, *rest]) if p.is_dir()]


def _sites(path: Path) -> Iterator[tuple[int, int, str]]:
    """The calls of one step file that send or build a text."""
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if not isinstance(node, ast.Call):
            continue
        name = getattr(node.func, "attr", getattr(node.func, "id", ""))
        if name in ("execute", "exec_driver_sql", "text"):
            yield node.lineno, node.end_lineno or node.lineno, name


def run(root: Path) -> tuple[Looked, int]:
    from sqlalchemy.dialects.postgresql import psycopg
    from sqlalchemy.inspection import _inspects

    from alembic import context as environment
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    offline = _offline()
    offline._stand_in_compiled()
    looked = Looked(root)
    _hooks(looked)

    from dotmac_kernel import planes, prerequisites
    from dotmac_kernel.migrations import verify

    verify.require_prerequisites = lambda *a, **k: None
    prerequisites.require_prerequisites = verify.require_prerequisites
    if (root / "app/migration_bindings.py").is_file():
        from app.migration_bindings import ASSEMBLY_PREREQUISITE_BINDINGS

        prerequisites.install_prerequisite_bindings(ASSEMBLY_PREREQUISITE_BINDINGS)
    prerequisites.resolve_depends_on = lambda *a, **k: ()
    environment.config = None  # no alembic run: a step takes its own catalogue
    installed: set[Any] = set()
    planes.selected_module_planes = lambda module: frozenset(installed)

    paths = [p for f in _folders(root) for p in offline._chain(sorted(f.glob("*.py")))]
    modules: dict[Path, Any] = {}
    for path in paths:
        try:
            modules[path] = offline._import(root, path)
        except Exception as fault:  # counted and said
            looked.stopped.add(
                f"{path.relative_to(root)}: not loaded: "
                f"{type(fault).__name__}: {str(fault)[:120]}"
            )
    dialect = psycopg.dialect()
    for number, (chosen, yes, rows) in enumerate(_PASSES):
        installed.clear()
        installed.update(planes.ModulePlane(p) for p in chosen)
        schema = offline.Schema()
        asking = number == _ASKING
        connection = _connection(offline, looked, yes, rows, asking)
        inspector = _inspector(offline, schema)
        _inspects(connection)(lambda _, found=inspector: found)
        ways = [(p, "upgrade") for p in paths]
        ways += [(p, "downgrade") for p in reversed(paths)]
        for path, way in ways:
            answers = getattr(modules.get(path), "OFFLINE_ANSWERS", None)
            own = connection
            if asking and answers:
                own = _connection(offline, looked, yes, rows, asking, answers)
                _inspects(own)(lambda _, found=inspector: found)
            step = getattr(modules.get(path), way, None)
            if step is None:
                continue
            where = str(path.relative_to(root))
            buffer = io.StringIO()
            inspector.so_far = buffer
            try:
                context = MigrationContext.configure(
                    dialect=dialect,
                    opts={"as_sql": True, "output_buffer": buffer},
                )
                impl = context.impl
                stand_in = own(impl, impl.connection)
                impl.connection = stand_in

                def sent(
                    construct: Any,
                    execution_options: Any = None,
                    multiparams: Any = None,
                    params: Any = None,
                    out: Any = impl,
                ) -> None:
                    given = list(multiparams or ()) or dict(params or {})
                    out.static_output(
                        _send(looked, out.dialect, construct, given) + ";"
                    )

                impl._exec = sent
                with Operations.context(context):
                    step()
                if way == "upgrade":
                    looked.ran.add(where)
            except Exception as fault:  # counted and said
                # the other runs answer what a step may refuse
                said = f"{way} stopped: {type(fault).__name__}: {str(fault)[:120]}"
                if asking and answers and way == "upgrade":
                    looked.found[(where, 0, "own")] = f"with its own answers: {said}"
                if not number:
                    looked.stopped.add(f"{where}: {said}")
            if way == "upgrade":
                schema.read(buffer.getvalue(), where)
    for path in paths:
        where = str(path.relative_to(root))
        if hasattr(modules.get(path), "upgrade") and where not in looked.ran:
            looked.found[(where, 0, "ran")] = "the upgrade ran through in no run"
        for fragment in getattr(modules.get(path), "OFFLINE_ANSWERS", {}):
            if fragment not in looked.asked:
                looked.found[(where, 0, fragment)] = f"nobody asks {fragment!r}"
        lines = looked.reached.get(where, set())
        for start, end, name in _sites(path):
            if not any(start <= line <= end for line in lines):
                looked.unread.add(f"{where}:{start}: {name}() reached by no run")
    for mark, (where, line) in looked.built.items():
        if mark not in looked.sent:
            looked.unread.add(f"{where}:{line}: a text built and never sent")
    return looked, len(paths)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("root", nargs="?", type=Path, default=ROOT)
    root = parser.parse_args(argv).root.resolve()
    sys.path[:0] = [str(root), *map(str, sorted((root / "packages").glob("*/src")))]
    sys.dont_write_bytecode = True
    logging.disable(logging.CRITICAL)
    warnings.simplefilter("ignore")
    os.environ.setdefault("DATABASE_URL", "postgresql+psycopg://x:x@localhost:1/x")
    os.environ.pop("DOTMAC_MIGRATION_BINDINGS", None)
    try:
        looked, steps = run(root)
    except (RuntimeError, OSError, SyntaxError, ImportError) as fault:
        print(f"step text: NOT checked: {fault}")
        return 2
    for line in looked.unread:
        if ": not compiled: " in line:
            where = line.split(":", 1)[0]
            looked.found[(where, 0, line)] = line.split(": ", 1)[1]
    for line in looked.stopped:
        if ": not loaded: " in line:
            where = line.split(":", 1)[0]
            looked.found[(where, 0, line)] = line.split(": ", 1)[1]
    for line in sorted(looked.unread | looked.stopped):
        print(f"not looked at: {line}")
    for (where, line, _), what in sorted(looked.found.items()):
        print(f"FOUND {where}:{line}: {what}")
    print(f"step files: {steps}; statements read: {len(looked.statements)}")
    print(f"not looked at: {len(looked.unread)}; stopped: {len(looked.stopped)}")
    print(f"findings (wrong text, or a step not read): {len(looked.found)}")
    if not looked.statements:
        print("step text: NOT checked: no statement was read")
        return 2
    return 1 if looked.found else 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
