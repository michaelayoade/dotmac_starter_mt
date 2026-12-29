"""The contract of each relationship, read from what is declared.

``NOT_SAID``: nothing declares it, and nothing is guessed. ``NONE``: the
question does not arise for this kind of relationship (it stores nothing, or no
person acts). Every other answer names a declaration or a rule the kernel
applies to every relationship of that shape.
"""

from __future__ import annotations

import ast
import importlib
import re
import sys
from collections.abc import Collection, Mapping
from dataclasses import replace
from functools import lru_cache
from pathlib import Path
from typing import Any, Final

NOT_SAID: Final = "not said"
NONE: Final = "-"
#: An answer no declaration gives for this relationship, but which follows for
#: certain from a key or another declaration. Counted apart from what is said.
WORKED: Final = "worked out from "
#: A point's word whose rule the kernel does not refuse yet: shown, not counted.
LISTED: Final = "said, only listed: "
#: Said by the owner of a table that is no record; the names are checked, the
#: whole is not proven.
BY_HAND: Final = "by hand: "
#: Before a writer named only as a function: counted apart.
ONLY_SAID: Final = "said, not enforced"

#: Field name and heading, in the order shown.
FIELDS: Final = (
    ("owner", "Owner"),
    ("contributor", "Contributor"),
    ("source", "From"),
    ("target", "To"),
    ("need", "Needed"),
    ("how_many", "How many"),
    ("read", "Read right"),
    ("write", "Write right"),
    ("visibility", "Who sees a record"),
    ("end_of_life", "At end of life"),
    ("deletion", "At deletion"),
    ("module_off", "Module off"),
    ("module_on", "On again"),
    ("transaction", "When"),
    ("after_fault", "After a fault"),
)

_SAVED = ("link", "child", "details", "shared")
_SHOWN_ONLY = ("record_button", "report")


def _command_objects() -> list[Any]:
    """The commands held as module constants. One built by a function at the
    time of asking is not found: its writes are then not checked."""
    from dotmac_kernel.commands import Command

    return [
        value
        for name, module in list(sys.modules.items())
        if name.startswith("dotmac_") and module is not None
        for value in list(vars(module).values())
        if isinstance(value, Command)
    ]


class Declared:
    """What the loaded application declares, looked up by name."""

    def __init__(self, manifests: Any) -> None:
        from dotmac_kernel import doctype, record_actions
        from dotmac_kernel.doctype_resource import all_resources
        from dotmac_kernel.models import Base

        self.doctype = doctype
        self.wired = record_actions._WIRED
        self.modules = {m.code: m for m in manifests}
        self.lists = {s.code: s for m in manifests for s in m.lists}
        self.datasets = {d.code: d for m in manifests for d in m.datasets}
        for item in all_resources():
            self.datasets.setdefault(item.data.code, item.data)
        self.kinds = dict(doctype._KINDS)
        self.points = {p.name: p for m in manifests for p in m.extension_points}
        self.commands = [*_command_objects(), *record_actions.wired_commands()]
        #: Actions a module's own function carries: what they declare is what
        #: they lock, so nothing is checked against it.
        self.carried = {
            command.name
            for command in record_actions.wired_commands()
            if record_actions.has_own(command.record, command.name.rpartition(".")[2])
        }
        #: ``module.table``: for the rows read from a database key alone.
        self.tables = {
            f"{m.code}.{table.name}": table
            for m in manifests
            for table in Base.metadata.tables.values()
            if table.schema == f"mod_{m.short_code}" and table.name in m.tables
        }

    def kind(self, dotted: str) -> tuple[Any, Any] | None:
        """``module.kind`` to its declaration and table."""
        found = self.kinds.get(dotted.rpartition(".")[2])
        if found is None or not dotted:
            return None
        declared, model = found
        if f"{declared.read.split('.', 1)[0]}.{declared.code}" != dotted:
            return None
        return declared, model.__table__


def contract(row: Any, said: Declared) -> dict[str, str]:
    row = _as_report(row, said)
    found = said.kind(row.source)
    kind, table = found if found else (None, None)
    above = said.kind(row.target)
    column = None
    if table is None:
        table = said.tables.get(row.source)
    if table is not None:
        name = "id" if row.sort == "added_fields" else row.column
        if row.type in _SAVED or row.sort == "added_fields":
            column = table.columns.get(name)
    out = {
        "owner": row.target_module,
        "contributor": row.module,
        "source": row.source,
        "target": row.target,
        "need": row.need if row.need not in ("", "undeclared") else NOT_SAID,
        "how_many": _how_many(row, column),
    }
    out["read"], out["write"] = _rights(row, said, kind)
    if row.type in _SAVED and getattr(kind, "written_by", "") == "command":
        # not refused yet, so shown and not counted
        out["write"] = f"{LISTED}a command of {row.module}"
    out["visibility"] = _visibility(row, said, kind)
    if kind is None and table is not None:
        _by_hand(out, row, said, table)
    out["deletion"] = _deletion(row, said, column)
    out["end_of_life"] = _end_of_life(row, said, kind, above)
    if out["end_of_life"] == NOT_SAID:
        out["end_of_life"] = _ends_by_removal(row, said, out["deletion"], column)
    if out["end_of_life"] == NOT_SAID and kind is None and table is not None:
        out["end_of_life"] = _rows_go(table)
    out["module_off"], out["module_on"] = _off_and_on(row, said, kind)
    out["transaction"], out["after_fault"] = _when(row, said, kind)
    if row.type == "action" and row.column == "asks":
        out.update(ASKED_COMMAND)
    point = said.points.get(row.target)
    if point is not None and row.sort in ("entry", "check", "report"):
        out.update(_point_words(point, said))
    return out


def _rows_go(table: Any) -> str:
    """When the rows of a table that is no record are removed, as its owner
    says."""
    from dotmac_kernel import table_words

    words = table_words.said(table)
    return NOT_SAID if words is None or not words.goes else BY_HAND + words.goes


def _actions(said: Declared) -> set[str]:
    """The declared actions: of a record (``module.record.action``) and of a
    list (``list.action``)."""
    found = {
        f"{kind.read.split('.', 1)[0]}.{kind.code}.{action.code}"
        for kind, _ in said.kinds.values()
        for action in kind.lifecycle.actions
    }
    return found | {
        f"{code}.{action.code}"
        for code, spec in said.lists.items()
        for action in spec.actions
    }


def _writers(said: Declared) -> set[str]:
    """Every name a module may give as what writes a table."""
    return _actions(said) | {
        name
        for code, manifest in said.modules.items()
        for name in (
            *getattr(manifest, "commands", ()),
            *(
                # some codes already hold their module's name
                w.code if w.code.startswith(f"{code}.") else f"{code}.{w.code}"
                for w in (
                    *getattr(manifest, "jobs", ()),
                    *getattr(manifest, "tasks", ()),
                )
            ),
            *(h.name for h in getattr(manifest, "event_handlers", ())),
        )
    }


def _is_function(name: str) -> bool:
    """``dotmac_x.module:function``, for a write that no command, job or
    handler names."""
    path, _, function = name.partition(":")
    if not path.startswith("dotmac_"):
        return False
    try:
        found: Any = importlib.import_module(path)
    except ImportError:
        return False
    for part in function.split("."):
        found = getattr(found, part, None)
    return callable(found)


#: Calls that write the model or table given first.
_WRITE_CALLS: Final = frozenset(
    "insert update delete pg_insert sqlite_insert sa_insert sa_update sa_delete "
    "bulk_insert_mappings bulk_update_mappings".split()
)
#: Calls that hand on the rows of what they are given.
_HAND_ON: Final = frozenset(
    "list tuple sorted reversed next scalar scalars execute".split()
)


@lru_cache(maxsize=1)
def _sources() -> tuple[tuple[str, str, str], ...]:
    """(module, path, text) of the packages' code; tests and migrations not."""
    root = Path(__file__).resolve().parents[1]
    found = []
    for path in sorted(root.glob("packages/*/src/**/*.py")):
        parts = path.relative_to(root).parts
        if "migrations" in parts or "tests" in parts:
            continue
        dotted = ".".join(parts[3:]).removesuffix(".py").removesuffix(".__init__")
        found.append((dotted, "/".join(parts), path.read_text()))
    return tuple(found)


def _called(call: ast.Call) -> str:
    func = call.func
    if isinstance(func, ast.Attribute):
        return func.attr
    return func.id if isinstance(func, ast.Name) else ""


def writes_of(source: str, here: str, model: Any) -> list[int]:
    """The lines of ``source`` (module ``here``) that make, change or remove rows
    of ``model``: by its class, its table, a row loaded in the same function, or
    SQL text. Not found: a row another function hands over, and names built at
    run time."""
    name, home = model.__name__, model.__module__
    tree = ast.parse(source)
    names = {name} if here == home else set()
    modules = {home}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                above = here.split(".")[: -node.level]
                base = ".".join([*above, *([base] if base else [])])
            for alias in node.names:
                if base in (home, home.split(".")[0]) and alias.name == name:
                    names.add(alias.asname or name)
                if f"{base}.{alias.name}" == home:
                    modules.add(alias.asname or alias.name)
        elif isinstance(node, ast.Import):
            modules |= {a.asname for a in node.names if a.name == home and a.asname}

    def is_model(node: ast.AST) -> bool:
        if isinstance(node, ast.Name):
            return node.id in names
        return (
            isinstance(node, ast.Attribute)
            and node.attr == name
            and ast.unparse(node.value) in modules
        )

    def is_table(node: ast.AST) -> bool:
        if isinstance(node, ast.Attribute) and node.attr == "__table__":
            return is_model(node.value)
        return is_model(node)

    def asks(node: ast.AST) -> bool:
        """Whether ``node`` asks the database for whole rows of the model."""
        return any(
            isinstance(n, ast.Call)
            and _called(n) in ("get", "get_one", "select", "query")
            and bool(n.args)
            and is_model(n.args[0])
            for n in ast.walk(node)
        )

    schema, _, table = model.__table__.fullname.rpartition(".")
    sql = re.compile(
        rf"(?i)\b(insert\s+into|update|delete\s+from)\s+([\w\"]+\.)?{table}\b"
    )
    lines: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if schema and sql.search(node.value):
                lines.add(node.lineno)
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        first = node.args[0] if node.args else None
        if is_model(func) or (
            _called(node) in _WRITE_CALLS and first is not None and is_table(first)
        ):
            lines.add(node.lineno)
        elif isinstance(func, ast.Attribute) and func.attr in _WRITE_CALLS:
            # Model.__table__.update(), and db.query(Model)...delete()
            queried = any(
                isinstance(n, ast.Call)
                and _called(n) == "query"
                and any(is_model(a) for a in n.args)
                for n in ast.walk(func.value)
            )
            on_table = (
                isinstance(func.value, ast.Attribute)
                and func.value.attr == "__table__"
                and is_model(func.value.value)
            )
            if queried or on_table:
                lines.add(node.lineno)

    for scope in ast.walk(tree):
        if isinstance(scope, ast.FunctionDef | ast.AsyncFunctionDef):
            lines |= _row_writes(scope, is_model, asks)
    return sorted(lines)


def _row_writes(scope: Any, is_model: Any, asks: Any) -> set[int]:
    """Lines of one function that change or remove a row it holds."""
    args = scope.args
    held = {
        a.arg
        for a in (*args.posonlyargs, *args.args, *args.kwonlyargs)
        if a.annotation is not None and any(map(is_model, ast.walk(a.annotation)))
    }

    def row(node: ast.AST) -> bool:
        if isinstance(node, ast.Name):
            return node.id in held
        if isinstance(node, ast.Subscript | ast.Starred):
            return row(node.value)
        if isinstance(node, ast.Call):
            if asks(node):
                return True
            if isinstance(node.func, ast.Attribute) and row(node.func.value):
                return True  # rows.all(), found.one()
            return _called(node) in _HAND_ON and any(map(row, node.args))
        if isinstance(node, ast.BoolOp):
            return any(map(row, node.values))
        return False

    binds: list[tuple[ast.AST, ast.AST]] = []
    for node in ast.walk(scope):
        if isinstance(node, ast.Assign):
            binds += [(t, node.value) for t in node.targets]
        elif isinstance(node, ast.AnnAssign | ast.NamedExpr) and node.value:
            binds.append((node.target, node.value))
        elif isinstance(node, ast.For | ast.comprehension):
            binds.append((node.target, node.iter))
    while True:
        more = {
            t.id
            for t, value in binds
            if isinstance(t, ast.Name)
            and t.id not in held
            and (asks(value) or row(value))
        }
        if not more:
            break
        held |= more

    found: set[int] = set()
    for node in ast.walk(scope):
        targets: list[Any] = []
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AugAssign | ast.AnnAssign):
            targets = [node.target]
        for target in targets:
            for one in target.elts if isinstance(target, ast.Tuple) else [target]:
                if isinstance(one, ast.Attribute) and row(one.value):
                    found.add(node.lineno)
        if isinstance(node, ast.Call) and node.args and row(node.args[0]):
            if _called(node) in ("setattr", "delete"):
                found.add(node.lineno)
    return found


def _written(model: Any) -> list[str]:
    """Where the packages' code writes ``model``, as path:line."""
    spelled = (model.__name__, model.__table__.fullname.rpartition(".")[2])
    return [
        f"{path}:{line}"
        for module, path, text in _sources()
        if any(word in text for word in spelled)
        for line in writes_of(text, module, model)
    ]


#: What a money check or total names is shown to whoever solves the exception:
#: a table's words say this right. A record's table is not asked for it: its
#: kind names one read right, its owner's, and can't be declared without one.
EXCEPTIONS_READ: Final = "accounting.exception.read"


def _in_money_text(table: str) -> list[str]:
    """The money checks and totals that name the table: in their SQL, or, where
    a check is a function, in its ``tables``."""
    from dotmac_kernel.money_checks import money_checks, money_totals

    # the kernel's own tables have no schema in their name; SQL may say public.
    name = re.compile(rf"(?<![\w.])(?:public\.)?{re.escape(table)}(?![\w.])")
    checks = money_checks()
    found = {q.code for q in (*checks, *money_totals()) if name.search(q.sql)}
    found |= {c.code for c in checks if table in getattr(c, "tables", ())}
    return sorted(found)


def unnamed_reads(tables: Collection[str]) -> list[str]:
    """Function checks that don't say what they read, or name no such table."""
    from dotmac_kernel.money_checks import money_checks

    wrong = []
    for check in money_checks():
        if check.rows is not None and not check.tables:
            wrong.append(f"{check.code}: a function, so name what it reads in tables=")
        wrong += [
            f"{check.code}: no table {t}" for t in check.tables if t not in tables
        ]
    return wrong


def wrong_words(said: Declared, words: Any) -> list[str]:
    """What an owner said by hand that the code contradicts."""
    rights = {
        permission.code
        for manifest in said.modules.values()
        for permission in getattr(manifest, "permissions", ())
    }
    name = words.model.__table__.fullname
    from dotmac_kernel.table_words import NOTHING, OF_THE_RECORD, point_of

    wrong = [
        f"{name}: no right {r}"
        for r in words.read
        if not (point_of(r) in said.points if point_of(r) else r in rights)
        and r != OF_THE_RECORD
    ]
    if EXCEPTIONS_READ not in words.read and (found := _in_money_text(name)):
        wrong.append(
            f"{name}: read by {', '.join(found)}, so read= names {EXCEPTIONS_READ}"
        )
    known = _writers(said)
    wrong += [
        f"{name}: nothing is named {w}"
        for w in words.written_by
        if w != NOTHING and not (_is_function(w) if ":" in w else w in known)
    ]
    if NOTHING in words.written_by:
        # nothing to name, so the code is read instead (D-1036)
        wrong += [
            f"{name}: said to be written by nothing, but {where} writes it"
            for where in _written(words.model)
        ]
    for command in said.commands:
        # nothing to compare with
        if not command.writes or command.name in said.carried:
            continue
        named = command.name in words.written_by
        if named and words.model not in command.writes:
            wrong.append(f"{name}: {command.name} does not write it")
        elif not named and words.model in command.writes:
            wrong.append(f"{name}: {command.name} writes it too")
    return wrong


def _by_hand(out: dict[str, str], row: Any, said: Declared, table: Any) -> None:
    """The owner's words for a table that is no record. A link's own declared
    write stays."""
    from dotmac_kernel import table_words

    words = table_words.said(table)
    if words is None:
        return
    if wrong := wrong_words(said, words):
        raise ValueError("; ".join(wrong))
    if words.shown:
        staff = " and ".join(words.read) or "no staff page shows it"
        answers = {"read": staff, "visibility": words.sees}
    else:
        unseen = f"shown nowhere; only {row.module} code reads it"
        answers = {"read": unseen, "visibility": unseen}
    # a function is found and nothing more: no right and no command holds it
    named = [w for w in words.written_by if ":" not in w]
    functions = [w for w in words.written_by if ":" in w]
    if functions:
        named.append(f"{ONLY_SAID}: " + ", ".join(functions))
    answers["write"] = ", ".join(named)
    for field, answer in answers.items():
        if out[field] == NOT_SAID:
            out[field] = f"{BY_HAND}{answer}"


#: A module's own run of another's command (``ModuleManifest.asks``), answered
#: once: ``run_command`` with no ``ground``. A refused command undoes its own
#: work; whether the caller's save fails too is the caller's (a job lists it).
ASKED_COMMAND: Final = {
    "read": "the called command's right",
    "write": (
        "what the called command declares, under its own right "
        "(or the act it says it follows)"
    ),
    "visibility": "the called module's records, under its own rights",
    "end_of_life": NONE,
    "after_fault": (
        "the command's work is undone and the caller's save with it (a job "
        "undoes that whole account, lists it and goes on with the others); "
        "money that came or went stands when only the books refuse, its entry "
        "waits; a repeat is done once"
    ),
}
ASKED_COMMAND.update({k: BY_HAND + v for k, v in ASKED_COMMAND.items() if v != NONE})


def _joined(parts: Any) -> str:
    return "; ".join(dict.fromkeys(parts))


def _point_words(point: Any, said: Declared) -> dict[str, str]:
    """What the point's owner said (``ExtensionPoint.asks`` and ``shown_by``)."""
    from dotmac_kernel.contributions import Check

    out: dict[str, str] = {}
    data = said.datasets.get(point.shown_by)
    if data is not None:
        out["read"] = str(data.permission)
        out["visibility"] = f"of {point.shown_by} only: its rows and their rights"
    if point.asks is None:
        return out
    _shown_to(out, point, said)
    if not point.asks:
        out["write"] = NONE
        out["transaction"] = "read at start"
        out["after_fault"] = "a wrong entry stops the app"
        return out
    when = {
        "save": "in the asker's save",
        "page": "when the page is read",
        "job": "by a job, its own save for each entry",
    }
    guard = point.entry_type is Check
    out["transaction"] = LISTED + _joined(when[a.when] for a in point.asks)
    writes = _joined(
        "what the entry writes is in the asker's save"
        if a.writes is True
        else "nothing"
        for a in point.asks
    )
    out["write"] = (
        writes if all(a.writes is True for a in point.asks) else LISTED + writes
    )
    faults = _joined(
        "that entry is left out, the rest stands"
        if a.fails == "leave_out"
        else "no: it could not be checked"
        if guard
        else "nothing is saved"
        for a in point.asks
    )
    kept = guard or all(a.fails == "leave_out" for a in point.asks)
    out["after_fault"] = faults if kept else LISTED + faults
    return out


def lets_seen(point: Any, said: Declared) -> list[tuple[str, Any]] | None:
    """``(giver, LetsSee)`` for the calls the owner says nothing of; ``None``
    where a giver that has such a call says nothing either."""
    unsaid = [a.attr for a in point.asks or () if not a.shown]
    found: list[tuple[str, Any]] = []
    for code, manifest in getattr(said, "modules", {}).items():
        for given in getattr(manifest, "contributions", ()):
            if given.point != getattr(point, "name", ""):
                continue
            entry = given.entry
            target = getattr(entry, "target", entry)
            if given.lets_see is not None:
                found.append((code, given.lets_see))
            elif any(
                getattr(entry, name, getattr(target, name, None)) is not None
                for name in unsaid
            ):
                return None
    return found


def _let_out(found: list[tuple[str, Any]]) -> str:
    return _joined(
        f"{', '.join(each.fields)}" + (" (kept by the asker)" if each.kept else "")
        for _, each in sorted(found, key=lambda item: item[0])
    )


def _shown_to(out: dict[str, str], point: Any, said: Declared) -> None:
    """The owner's word on who sees what the entries give, by hand. Said of
    every call, or by every giver that has the call (``lets_see``), or not at
    all; ``shown_by`` wins."""
    from dotmac_kernel.contributions import shown_words

    words = [a.shown for a in point.asks or ()]
    let: list[tuple[str, Any]] = []
    if not all(words):
        let = lets_seen(point, said) or []
        if not let:
            return
        words = [w for w in words if w]
    words += [point.shown] if point.shown else []
    if not words and not let:
        return
    if let or any(w != "nothing" for w in words):
        words = [w for w in words if w != "nothing"]
    read, seen = [], []
    if let:
        read.append(f"let out by the giver: {_let_out(let)}")
        seen.append(f"whom the asker shows it: {_let_out(let)}")
    for word in dict.fromkeys(w for said_of in words for w in shown_words(said_of)):
        if word == "nothing":
            read.append("nothing is shown")
            seen.append("nothing is shown")
        elif word == "own_right":
            read.append("the entry applies its own read right for the viewer")
            seen.append("what the viewer may read there")
        elif word == "entry_right":
            read.append("the right the entry names, applied by the asker")
            seen.append("who holds the right the entry names")
        elif word.startswith("outsider:"):
            for name in word.removeprefix("outsider:").split(","):
                if said.kind(name) is None:
                    raise ValueError(f"shown: {name!r} is no record kind")
                read.append(f"no staff right: their own {name}, on its page or link")
                seen.append(f"a person who is not staff, of their own {name} only")
        else:
            for name in word.removeprefix("asker:").split(","):
                read.append(f"{_right_of(said, name)}, the right of {name}")
                seen.append(f"through {name}")
    out.setdefault("read", BY_HAND + _joined(read))
    out.setdefault("visibility", BY_HAND + _joined(seen))


def _right_of(said: Declared, name: str) -> str:
    """The read right of a list, data object or record kind."""
    right = _list_read(said, name)
    if right == NOT_SAID:
        found = said.kind(name)
        if found is None:
            raise ValueError(f"shown: {name!r} is no list, data object or record")
        right = found[0].read
    return right


def _how_many(row: Any, column: Any) -> str:
    if row.cardinality:
        return row.cardinality
    if row.type == "shared":
        if column is None:
            return NOT_SAID
        return "optional" if column.nullable else "one"
    return NONE


def _list_read(said: Declared, code: str) -> str:
    found = said.lists.get(code)
    if found is not None:
        return found.read
    data = said.datasets.get(code)
    return data.permission if data is not None else NOT_SAID


def _button(row: Any, said: Declared) -> Any:
    manifest = said.modules.get(row.module)
    return next(
        (b for b in getattr(manifest, "record_buttons", ()) if b.key == row.column),
        None,
    )


def _report(row: Any, said: Declared) -> Any:
    manifest = said.modules.get(row.module)
    return next(
        (
            c.entry
            for c in getattr(manifest, "contributions", ())
            if c.point == row.target and getattr(c.entry, "code", "") == row.column
        ),
        None,
    )


def _read_from(entry: Any) -> str:
    """The data a report or a measure is worked out from."""
    shape = getattr(entry, "shape", None)
    return entry.dataset if shape is None else shape.dataset


def _as_report(row: Any, said: Declared) -> Any:
    """A measure is read like a report: from one dataset, by its right, nothing
    stored. Any other contributed entry stays as it is."""
    if row.sort != "entry" or row.target != "reporting.measures":
        return row
    return replace(row, sort="report") if _report(row, said) is not None else row


def _rights(row: Any, said: Declared, kind: Any) -> tuple[str, str]:
    if row.sort == "record_button":
        button = _button(row, said)
        if button is None:
            return NOT_SAID, NONE
        if button.route:
            return button.permission, NONE
        spec = said.lists.get(button.list_code)
        action = None if spec is None else {a.code: a for a in spec.actions}
        right = None if action is None else action.get(button.action)
        return (NOT_SAID if right is None else str(right.permission)), NONE
    if row.sort == "report":
        entry = _report(row, said)
        data = None if entry is None else said.datasets.get(_read_from(entry))
        return (NOT_SAID if data is None else data.permission), NONE
    if row.type == "related":
        if row.cardinality == "many":
            return _list_read(said, row.source), NONE
        return (_list_read(said, row.source) if kind is None else kind.read), NONE
    if row.type in ("event", "application"):
        return "the system", "the system"
    read = row.read or (NOT_SAID if kind is None else kind.read)
    write = row.write
    if not write and row.type == "shared" and kind is not None:
        write = kind.change
    if not write and row.type in _SAVED and kind is not None:
        write = f"{WORKED}the kind's change right: {kind.change}"
    return read, write or NOT_SAID


def _seen(kind: Any) -> str:
    if kind.parent:
        who = f"through {', '.join(kind.parents)}"
    else:
        who = f"everyone with {kind.read}"
    others = ", ".join(sorted({s.audience for s in kind.shown}))
    who = f"{who}; also {others} (their own)" if others else who
    return f"{who}; also {kind.seen_also}" if kind.seen_also else who


def _visibility(row: Any, said: Declared, kind: Any) -> str:
    if row.type in ("event", "application") or row.sort == "check":
        return NONE
    if row.sort == "record_button":
        return "on the record, with the button's right"
    if row.sort == "report":
        entry = _report(row, said)
        data = None if entry is None else said.datasets.get(_read_from(entry))
        if data is None:
            return NOT_SAID
        if data.sees_all:
            return f"own rows; all with {data.sees_all}"
        return f"the rows of {data.code}"
    if row.type == "related" and (
        row.cardinality == "many"
        or (kind is None and _list_read(said, row.source) != NOT_SAID)
    ):
        return "who may read the list"
    return NOT_SAID if kind is None else _seen(kind)


def _end_of_life(row: Any, said: Declared, kind: Any, above: Any) -> str:
    if row.type == "related" or row.sort in (*_SHOWN_ONLY, "check", "entry"):
        return NONE
    if row.sort == "bookkeeping_rule":
        if kind is None:
            return NOT_SAID
        actions = {a.code: a for a in kind.lifecycle.actions}
        if actions[row.column].reverses:
            return "this is the reversal"
        if any(a.reverses for a in kind.lifecycle.actions):
            return "undone by the record's reversal"
        # posted records are never changed or deleted
        return (
            f"{BY_HAND}what it booked stays; no step of this record reverses it, "
            "only a new booking"
        )
    if row.type == "application":
        # one for flows and callbacks: ``connections.retire`` and ``local``
        return (
            f"{BY_HAND}retiring the connection (refused while anything still "
            "needs it) keeps what was saved; nothing waiting on it is applied "
            "and no new call is taken"
        )
    if row.type == "event":
        return (
            f"{BY_HAND}a told event is not taken back; what the handler wrote "
            "stays unless a later event changes it"
        )
    if row.type == "action":
        if kind is None:
            return NOT_SAID
        step = next((a for a in kind.lifecycle.actions if a.code == row.column), None)
        if step is None:
            return NOT_SAID
        return f"offered from {', '.join(step.from_states)}"
    held = row.type in ("child", "details")
    if held and above is not None and kind is not None and row.column != kind.other_end:
        life = above[0].lifecycle
        if not life.actions:
            return NOT_SAID
        still = sorted(
            {s for n, states in life.open if n == f"lines:{kind.code}" for s in states}
        )
        kept = f", open in {', '.join(still)}" if still else ""
        return f"fixed once the record leaves {life.start}{kept}"
    # what happens to this link when the other record ends is nowhere declared
    return NOT_SAID


def _ends_by_removal(row: Any, said: Declared, deletion: str, column: Any) -> str:
    """What happens to the link when the other record goes: the database key or
    the kernel says it. An optional reference has no database key: the kernel's
    save refuses there. Any other id without a key stays not said."""
    if row.type not in _SAVED or deletion in (NONE, NOT_SAID):
        return NOT_SAID
    declared = None if column is None else said.doctype.field_of(column)
    keyed = column is not None and any(
        column.name in key.column_keys and column.name != "tenant_id"
        for key in column.table.foreign_key_constraints
    )
    if declared is not None and declared.of and not keyed:
        by = "the kernel's save (no database key)"
    else:
        by = "the database key"
    return f"{WORKED}{by}: when the other goes, {deletion}"


def _deletion(row: Any, said: Declared, column: Any) -> str:
    if row.type not in _SAVED and row.sort != "added_fields":
        return NONE
    if column is None:
        return NOT_SAID
    declared = said.doctype.field_of(column)
    if declared is not None and declared.of:
        return "refused while used"
    words = {
        "RESTRICT": "refused while used",
        "NO ACTION": "refused while used",
        "CASCADE": "goes with it",
        "SET NULL": "the link is emptied",
    }
    found = {
        words.get((key.ondelete or "NO ACTION").upper(), NOT_SAID)
        for key in column.table.foreign_key_constraints
        if column.name in key.column_keys and column.name != "tenant_id"
    }
    # two keys on one column that say different things: not certain
    return found.pop() if len(found) == 1 else NOT_SAID


def _off_and_on(row: Any, said: Declared, kind: Any) -> tuple[str, str]:
    """The other module switched off, then on again. A contributor's own things
    are off with it: the kernel's rule for every module."""
    if row.need == "kernel":
        return "the kernel is never off", NONE
    if row.need == "own":
        return "both are one module", "as it was"
    if row.need in ("", "undeclared"):
        return NOT_SAID, NOT_SAID
    if row.type == "event":
        handler = next(
            (
                h
                for h in getattr(said.modules.get(row.module), "event_handlers", ())
                if h.name == row.column
            ),
            None,
        )
        after = "" if handler is None else handler.after_absence
        if not after:
            on = NOT_SAID
        elif after == "nothing":
            on = "nothing is caught up"
        else:
            on = f"caught up by {after}"
        return "not run while off", on
    if row.need == "required":
        owner = said.modules.get(row.target_module)
        if owner is not None and owner.stays_on:
            return f"{row.target_module} stays on", NONE
        return f"off together with {row.target_module}", "as it was"
    if row.type == "action":
        step = None
        if kind is not None:
            step = next(
                (a for a in kind.lifecycle.actions if a.code == row.column), None
            )
        if step is None:
            return NOT_SAID, NOT_SAID
        if step.needs:
            return "the step is not offered", "offered again"
        return "the step is offered without that part", "with that part again"
    if row.type == "application":
        return NOT_SAID, NOT_SAID
    if row.type in _SAVED:
        return "stored stays; nothing new is picked", "as it was"
    return "left out while off; stored stays", "back as declared"


def _when(row: Any, said: Declared, kind: Any) -> tuple[str, str]:
    """In one transaction or later, and how it is made right after a fault."""
    if row.type == "related" or row.sort in _SHOWN_ONLY:
        return "reads only", NONE
    if row.type in _SAVED:
        return "the same save", "nothing is saved"
    if row.sort == "added_fields":
        return "its own save", "nothing is saved"
    if row.type == "action":
        return "by command, the same save", "nothing is saved; a key is done once"
    if row.type == "event":
        handler = next(
            (
                h
                for h in getattr(said.modules.get(row.module), "event_handlers", ())
                if h.name == row.column
            ),
            None,
        )
        dead = "" if handler is None else handler.dead_letter or ""
        again = "the relay tries again"
        return "by event, later", f"{again}; then {dead}" if dead else again
    if row.type == "application":
        # one runner for flows and callbacks (integration's ``local``)
        return "by the integrator, later", (
            "that record is undone; tried again, then set aside"
        )
    if row.sort == "bookkeeping_rule" and kind is not None:
        command = said.wired.get((kind.code, row.column))
        if command is None:
            return NOT_SAID, NOT_SAID
        bookings = (command.booking, *command.more_bookings)
        if any(b is not None and b.may_wait for b in bookings):
            return "the same save, or booked later", "it waits and is booked again"
        return "the same save", "nothing is saved"
    if row.sort == "check":
        return NOT_SAID, "a check that fails counts as no"
    return NOT_SAID, NOT_SAID


def worked_out(contracts: Mapping[str, Mapping[str, str]]) -> dict[str, int]:
    """Per question, how many answers are worked out and not said."""
    return {
        heading: sum(1 for c in contracts.values() if c[name].startswith(WORKED))
        for name, heading in FIELDS
    }


def unanswered_by_owner(
    contracts: Mapping[str, Mapping[str, str]], modules: Mapping[str, str]
) -> dict[str, dict[str, int]]:
    """``modules``: relationship id to the module that holds it."""
    out: dict[str, dict[str, int]] = {}
    for name, said in contracts.items():
        held = out.setdefault(modules[name], {})
        for field, heading in FIELDS:
            if said[field] == NOT_SAID:
                held[heading] = held.get(heading, 0) + 1
    return out


def not_said(contracts: Mapping[str, Mapping[str, str]]) -> list[tuple[str, int]]:
    """Per question, how many relationships have no answer, most first."""
    counts = [
        (heading, sum(1 for c in contracts.values() if c[name] == NOT_SAID))
        for name, heading in FIELDS
    ]
    return sorted((c for c in counts if c[1]), key=lambda c: (-c[1], c[0]))
