"""The writes `dotmac_kernel.write_rules` can't see, and the tables it can't
judge. A listing: it refuses nothing by itself.

Listed, in ``packages/*/src`` and ``app`` (migrations apart):

* SQL text that writes a mapped table (``INSERT``, ``UPDATE``, ``DELETE``),
* ``insert()`` statements, and ``update()``/``delete()`` on a table object or
  run on a connection (ORM ``update(Model)``/``delete(Model)`` are seen),
* ``bulk_insert_mappings`` and its like,
* mapped tables with no definition that nothing says are never deleted, or
  when they are (``table_words.say(..., goes=)``).

    python scripts/unseen_writes.py [root]              the whole list
    python scripts/unseen_writes.py --base <rev> [root] only new ones fail
        (exit 1), so the number never rises. Exit 2: <rev> can't be read.

Source is read; nothing is run. Not seen: SQL built from parts that name no
table, and a model handed around under another name.
"""

from __future__ import annotations

import argparse
import ast
import io
import os
import re
import subprocess
import sys
import tarfile
import tempfile
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

# git here never fetches what this partial clone lacks (D-1369)
os.environ["GIT_NO_LAZY_FETCH"] = "1"

ROOT = Path(__file__).resolve().parents[1]
_SQL = re.compile(
    r"\b(INSERT\s+INTO|UPDATE|DELETE\s+FROM)\s+(?:ONLY\s+)?([\w\"{}.]+)", re.I
)
_STATEMENTS = frozenset({"insert", "update", "delete", "pg_insert", "sqlite_insert"})
_SQLALCHEMY = frozenset({"sa", "sqlalchemy", "postgresql", "sqlite"})
_BULK = frozenset({"bulk_insert_mappings", "bulk_save_objects", "bulk_update_mappings"})


@dataclass(frozen=True, order=True)
class Write:
    file: str
    line: int
    owner: str
    how: str
    table: str
    #: The table has a definition.
    declared: bool = False


@dataclass(frozen=True)
class Model:
    table: str
    file: str
    defined: bool


def _sources(root: Path) -> Iterator[Path]:
    for folder in (*sorted(root.glob("packages/*/src/dotmac_*")), root / "app"):
        for path in sorted(folder.rglob("*.py")):
            if "migrations" not in path.relative_to(root).parts:
                yield path


def _owner(name: str) -> str:
    parts = Path(name).parts
    return parts[3].removeprefix("dotmac_") if parts[0] == "packages" else "app"


def _name(node: ast.AST) -> str:
    return getattr(node, "attr", getattr(node, "id", ""))


def _first_text(node: ast.AST) -> str:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return ""


def _models(trees: dict[str, ast.Module]) -> tuple[dict, set[str]]:
    """Every mapped table by class or table variable name, and the tables said
    never to be deleted."""
    found: dict[str, list[Model]] = {}
    named: set[str] = set()
    never: set[str] = set()
    #: Models whose owner says when their rows are removed.
    going: set[str] = set()
    for tree in trees.values():
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            if _name(node.func) in ("existing", "adopt") and node.args:
                named.add(_name(node.args[0]))
            if _name(node.func) == "never_deleted" and node.args:
                never.add(_first_text(node.args[0]))
            if _name(node.func) == "say" and node.args:
                if any(k.arg == "goes" and _first_text(k.value) for k in node.keywords):
                    going.add(_name(node.args[0]))
        for node in tree.body:
            if (
                isinstance(node, ast.AnnAssign | ast.Assign)
                and _name(getattr(node, "target", None)) == "_NEVER"
                and isinstance(node.value, ast.Dict)
            ):
                never |= {_first_text(key) for key in node.value.keys if key}
    for file, tree in trees.items():
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                said = {
                    _name(target): line.value
                    for line in node.body
                    if isinstance(line, ast.Assign | ast.AnnAssign)
                    for target in getattr(line, "targets", None) or [line.target]  # type: ignore[union-attr]
                }
                if table := _first_text(said.get("__tablename__")):
                    defined = "__kind__" in said or node.name in named
                    found.setdefault(node.name, []).append(Model(table, file, defined))
                    if node.name in going:
                        never.add(table)
            elif (
                isinstance(node, ast.Assign)
                and isinstance(node.value, ast.Call)
                and _name(node.value.func) == "Table"
                and node.value.args
            ):
                if table := _first_text(node.value.args[0]):
                    for target in node.targets:
                        found.setdefault(_name(target), []).append(
                            Model(table, file, _name(target) in named)
                        )
    return found, never


def _model(
    models: dict[str, list[Model]], imports: dict[str, str], file: str, name: str
) -> Model | None:
    """The model this file means by ``name``: its own, the imported package's,
    or the only one there is."""
    candidates = models.get(name, [])
    for where in (file, imports.get(name, "")):
        here = [m for m in candidates if where and where in m.file]
        if here:
            return here[0]
    return candidates[0] if len(candidates) == 1 else None


def _imported(tree: ast.Module) -> dict[str, str]:
    """``name -> package directory`` it was imported from."""
    return {
        alias.asname or alias.name: f"/{node.module.split('.')[0]}/"
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module
        for alias in node.names
    }


def _sql(node: ast.AST) -> str:
    """The words of a string or f-string; a filled part is ``{}``."""
    if isinstance(node, ast.JoinedStr):
        return "".join(_first_text(part) or "{}" for part in node.values)
    return _first_text(node)


def _docstrings(tree: ast.Module) -> set[int]:
    owners = (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
    return {
        id(node.body[0].value)
        for node in ast.walk(tree)
        if isinstance(node, owners) and node.body and isinstance(node.body[0], ast.Expr)
    }


def unseen(root: Path) -> tuple[list[Write], list[tuple[str, str, str]]]:
    """``(writes, [(owner, table, file)] with no definition)``."""
    trees = {
        str(path.relative_to(root)): ast.parse(path.read_text("utf-8"))
        for path in _sources(root)
    }
    models, never = _models(trees)
    tables = {m.table for group in models.values() for m in group}
    declared = {m.table for group in models.values() for m in group if m.defined}
    writes: list[Write] = []
    for file, tree in trees.items():
        imports = _imported(tree)
        skipped = _docstrings(tree)
        inside: set[int] = set()

        def add(node: ast.AST, how: str, table: str, file: str = file) -> None:
            where = (file, node.lineno, _owner(file))  # type: ignore[attr-defined]
            writes.append(Write(*where, how, table, table in declared))

        on_connection = {
            id(node.args[0])
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and _name(node.func) == "execute"
            and "conn" in _name(getattr(node.func, "value", node)).lower()
            and node.args
        }
        ours = {
            alias.asname or alias.name
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom)
            and (node.module or "").startswith("sqlalchemy")
            for alias in node.names
        }
        for node in ast.walk(tree):
            if isinstance(node, ast.JoinedStr):
                inside |= {id(part) for part in node.values}
            if (
                isinstance(node, ast.JoinedStr | ast.Constant)
                and id(node) not in skipped | inside
            ):
                for verb, target in _SQL.findall(_sql(node)):
                    table = target.replace('"', "").rsplit(".", 1)[-1]
                    if table in tables or (
                        isinstance(node, ast.JoinedStr) and "{}" in table
                    ):
                        add(node, f"sql {verb.split()[0].lower()}", table)
            if not isinstance(node, ast.Call):
                continue
            called = _name(node.func)
            if called in _BULK:
                add(node, called, "?")
                continue
            if called not in _STATEMENTS:
                continue
            value = getattr(node.func, "value", None)
            target = node.args[0] if node.args else None
            # ``X.__table__.delete()`` and ``table.delete()``
            direct = value is not None and not node.args
            if direct:
                target = value
            elif value is not None and _name(value) not in _SQLALCHEMY:
                continue
            elif value is None and called not in ours:
                continue
            if target is None:
                continue
            raw = _name(target) == "__table__"
            if raw:
                target = target.value  # type: ignore[attr-defined]
            model = _model(models, imports, file, _name(target))
            kind = called.removeprefix("pg_").removeprefix("sqlite_")
            connected = id(node) in on_connection
            if model is None:
                # A table made or handed around in code: named as written.
                said = ast.unparse(target)
                if not direct and (kind == "insert" or connected or "table" in said):
                    add(node, kind, said)
                continue
            if kind == "insert" or raw or direct or connected:
                add(node, kind, model.table)
    bare = sorted(
        {
            (_owner(m.file), m.table, m.file)
            for group in models.values()
            for m in group
            if not m.defined and m.table not in never
        }
    )
    return sorted(set(writes)), bare


def new_since(before: tuple, now: tuple) -> tuple[list[Write], list]:
    """What wasn't there before: a write is its file, way and table, so a moved
    line is the same one."""
    left = Counter((w.file, w.how, w.table) for w in before[0])
    added = []
    for write in now[0]:
        key = (write.file, write.how, write.table)
        if left[key]:
            left[key] -= 1
        else:
            added.append(write)
    had = {table for _, table, _ in before[1]}
    return added, [row for row in now[1] if row[1] not in had]


def at_revision(root: Path, rev: str) -> tuple:
    packed = subprocess.run(
        [
            "git",
            "-C",
            str(root),
            "archive",
            "--format=tar",
            rev,
            "--",
            "packages",
            "app",
        ],
        check=True,
        capture_output=True,
    ).stdout
    with tempfile.TemporaryDirectory() as folder:
        with tarfile.open(fileobj=io.BytesIO(packed)) as tar:
            for member in tar:
                if member.isfile() and member.name.endswith(".py"):
                    tar.extract(member, folder, filter="data")
        return unseen(Path(folder))


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Writes the write rules can't see.")
    parser.add_argument("root", nargs="?", type=Path, default=ROOT)
    parser.add_argument("--base", help="fail only on what this revision hadn't")
    said = parser.parse_args(argv[1:])
    root = said.root.resolve()
    now = unseen(root)
    shown, total = now, ""
    if said.base:
        try:
            before = at_revision(root, said.base)
        except (OSError, subprocess.CalledProcessError, tarfile.TarError):
            print(f"the base {said.base!r} can't be read")
            return 2
        shown = new_since(before, now)
        total = f"; at the base {len(before[0])} and {len(before[1])}"
    for write in shown[0]:
        note = " (declared)" if write.declared else ""
        print(
            f"{write.file}:{write.line}: {write.owner}: "
            f"{write.how} {write.table}{note}"
        )
    for owner, table, file in shown[1]:
        print(f"{file}: {owner}: no definition: {table}")
    print(
        f"{len(now[0])} unseen writes, {len(now[1])} tables with no definition{total}"
    )
    return 1 if said.base and (shown[0] or shown[1]) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
