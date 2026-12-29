"""What may be done with each record kind and what undoes each action.

An answer is ``said: ...`` (``ends=``, ``fixed=``, ``undone_by=``), ``worked out
from ...`` (naming the declaration or database key it follows from) or ``not
said``. A module deleting by itself is listed, and answers nothing.
"""

from __future__ import annotations

import ast
from collections.abc import Iterator
from functools import cache
from pathlib import Path
from typing import Any, Final

NOT_SAID: Final = "not said"
WORKED: Final = "worked out from "
SAID: Final = "said: "
BY_HAND: Final = "by hand: "
OPERATIONS: Final = (
    ("make", "Make"),
    ("read", "Read"),
    ("change", "Change"),
    ("remove", "End or remove"),
    ("restore", "Back"),
    ("refused", "What refuses removal"),
)
ROOT = Path(__file__).resolve().parents[1]


def _trees() -> Iterator[tuple[str, Path, ast.Module]]:
    for path in sorted(ROOT.glob("packages/*/src/dotmac_*/**/*.py")):
        if {"migrations", "testing"} & set(path.parts):
            continue
        package = path.relative_to(ROOT / "packages").parts[2]
        yield package, path, ast.parse(path.read_text("utf-8"))


def _is_function(name: str) -> bool:
    """``dotmac_x.module:function``: a page or a money door has another shape."""
    return name.startswith("dotmac_") and ":" in name and " " not in name


@cache
def _sources() -> dict[str, tuple[ast.Module, str]]:
    """Every module of the packages and the app, read and not imported: its tree
    and the package its relative imports start from."""
    found = {}
    for path in [
        *ROOT.glob("packages/*/src/**/*.py"),
        *ROOT.glob("app/**/*.py"),
    ]:
        if {"migrations", "testing", "tests"} & set(path.parts):
            continue
        parts = path.relative_to(ROOT).with_suffix("").parts
        if parts[0] == "packages":
            parts = parts[3:]
        whole = parts[-1] == "__init__"
        name = ".".join(parts[:-1] if whole else parts)
        above = name if whole else name.rpartition(".")[0]
        found[name] = (ast.parse(path.read_text("utf-8")), above)
    return found


@cache
def _imported(module: str) -> dict[str, str]:
    """What each imported name of a module stands for."""
    tree, above = _sources()[module]
    names = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                parts = above.split(".")
                parts = parts[: len(parts) - node.level + 1]
                base = ".".join([*parts, *([node.module] if node.module else [])])
            for alias in node.names:
                names[alias.asname or alias.name] = f"{base}.{alias.name}"
        elif isinstance(node, ast.Import):
            for alias in node.names:
                first = alias.name.partition(".")[0]
                names[alias.asname or first] = alias.name if alias.asname else first
    return names


def _functions(tree: ast.Module) -> Iterator[tuple[str, ast.FunctionDef]]:
    """The functions of a module and the methods of its classes."""
    for node in tree.body:
        if isinstance(node, ast.FunctionDef):
            yield node.name, node
        elif isinstance(node, ast.ClassDef):
            for inner in node.body:
                if isinstance(inner, ast.FunctionDef):
                    yield f"{node.name}.{inner.name}", inner


def _dotted_name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        above = _dotted_name(node.value)
        return f"{above}.{node.attr}" if above else ""
    return ""


def _followed(target: str) -> str:
    """Through the front doors that pass a name on."""
    for _ in range(6):
        module, _, name = target.rpartition(".")
        if module not in _sources() or name not in _imported(module):
            break
        target = _imported(module)[name]
    return target


def _own_function(
    name: str, model: type, owner: str
) -> tuple[str, ast.FunctionDef | None]:
    """The function ``name`` says, of the record's own package; or why not."""
    module, _, function = name.partition(":")
    own = {model.__module__.split(".")[0], f"dotmac_{owner}"}
    if module.split(".")[0] not in own:
        return f"{name} is not of the record's own package", None
    tree = _sources().get(module, (None, ""))[0]
    body = dict(_functions(tree)).get(function) if tree else None
    if body is None:
        return f"nothing is named {name}", None
    return "", body


def _unused(name: str, body: ast.FunctionDef) -> str:
    """Somebody outside its own body reads it, calls it or hands it on. A method
    is reached through its class, so the class is what somebody makes or hands
    on, outside the class."""
    module, _, function = name.partition(":")
    held, dot, _ = function.rpartition(".")
    own: ast.stmt = body
    if dot:
        own = next(
            node
            for node in _sources()[module][0].body
            if isinstance(node, ast.ClassDef) and node.name == held
        )
        function = held
    inside = range(own.lineno, (own.end_lineno or own.lineno) + 1)
    if all(
        where == module and line in inside
        for where, line in _mentions().get(f"{module}.{function}", ())
    ):
        return f"nobody calls {name}"
    return ""


def _function_problem(name: str, model: type, owner: str) -> str:
    """Why a function cannot stand for what makes a record: it is in the record's
    own package, builds the record itself, and somebody calls it or hands it on."""
    wrong, body = _own_function(name, model, owner)
    if body is None:
        return wrong
    if not any(
        isinstance(node, ast.Call) and _name_of(node.func) == model.__name__
        for node in ast.walk(body)
    ):
        return f"{name} does not build {model.__name__}"
    return _unused(name, body)


def _name_of(node: ast.AST) -> str:
    return str(getattr(node, "attr", getattr(node, "id", "")))


def _only_typed(tree: ast.Module) -> set[ast.AST]:
    """The names a module only types or tests with."""
    said: list[ast.AST | None] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.arg | ast.AnnAssign):
            said.append(node.annotation)
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            said.append(node.returns)
        elif isinstance(node, ast.Call) and _name_of(node.func) in (
            "isinstance",
            "issubclass",
        ):
            said.extend(node.args[1:])
    return {inner for one in said if one for inner in ast.walk(one)}


@cache
def _mentions() -> dict[str, set[tuple[str, int]]]:
    """Where each name is read, called or handed on, by its whole name."""
    found: dict[str, set[tuple[str, int]]] = {}
    for module, (tree, _) in _sources().items():
        names = _imported(module)
        typed = _only_typed(tree)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Name | ast.Attribute) or node in typed:
                continue
            if not isinstance(node.ctx, ast.Load):
                continue
            head, _, rest = _dotted_name(node).partition(".")
            if not head:
                continue
            target = names.get(head, f"{module}.{head}")
            if rest:
                target = f"{target}.{rest}"
            found.setdefault(_followed(target), set()).add((module, node.lineno))
    return found


def _tables(tree: ast.Module) -> dict[str, set[str]]:
    """The module's own tables of words: a name bound at module level to a dict
    of which every value is written out."""
    found = {}
    for node in tree.body:
        if isinstance(node, ast.Assign):
            names = node.targets
        elif isinstance(node, ast.AnnAssign):
            names = [node.target]
        else:
            continue
        said = node.value
        if isinstance(said, ast.Dict) and all(
            key is not None and isinstance(value, ast.Constant)
            for key, value in zip(said.keys, said.values, strict=True)
        ):
            words = {value.value for value in said.values}  # type: ignore[attr-defined]
            found.update({_name_of(name): words for name in names})
    return found


def _takes(
    body: ast.AST,
    helpers: dict[str, Any],
    tables: dict[str, set[str]],
    model: str,
    code: str,
) -> bool:
    """Whether ``body`` takes the step: under ``acting``, itself or through a
    helper of its own module that does. The word is written in the call, or is
    one of a table of the module that the call reads."""

    def says(arg: ast.expr) -> bool:
        if isinstance(arg, ast.Constant):
            return arg.value == code
        return isinstance(arg, ast.Subscript) and code in tables.get(
            _name_of(arg.value), set()
        )

    for call in ast.walk(body):
        if not isinstance(call, ast.Call) or not any(map(says, call.args)):
            continue
        name = _name_of(call.func)
        held = [call]
        if name != "acting":
            helper = helpers.get(name)
            held = [
                inner
                for inner in (ast.walk(helper) if helper else ())
                if isinstance(inner, ast.Call) and _name_of(inner.func) == "acting"
            ]
        if any(_name_of(a) == model for one in held for a in one.args):
            return True
    return False


def inside_problem(name: str, model: type, owner: str, code: str) -> str:
    """Why a function cannot stand for where a job's step is taken: it is in the
    record's own package, takes this step (:func:`_takes`), and somebody calls it
    or hands it on."""
    module, _, function = name.partition(":")
    own = {model.__module__.split(".")[0], f"dotmac_{owner}"}
    if module.split(".")[0] not in own:
        return f"{name} is not of the record's own package"
    tree = _sources().get(module, (None, ""))[0]
    functions = dict(_functions(tree)) if tree else {}
    body = functions.get(function)
    if body is None:
        return f"nothing is named {name}"
    if not _takes(body, functions, _tables(tree), model.__name__, code):
        return f"{name} does not take the step {code} of {model.__name__}"
    lines = range(body.lineno, (body.end_lineno or body.lineno) + 1)
    if all(
        where == module and line in lines
        for where, line in _mentions().get(f"{module}.{function}", ())
    ):
        return f"nobody calls {name}"
    return ""


@cache
def _pressed() -> set[tuple[str, str]]:
    """``(package, word)`` for every word a call that carries a step out is
    given: what can be read of a job taking it. ``asked_command`` counts only
    in a function that runs what it asks for (``run_command``)."""
    return {
        (module.split(".")[0], arg.value)
        for module, (tree, _) in _sources().items()
        for node in (
            *(
                one
                for one in ast.walk(tree)
                if isinstance(one, ast.Call)
                and _name_of(one.func) in ("carry_out", "move_by_job", "press")
            ),
            *(
                asked
                for _, function in _functions(tree)
                if _calls_named(function, "run_command")
                for asked in _calls_named(function, "asked_command")
            ),
        )
        for arg in node.args
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str)
    }


def _calls_named(body: ast.AST, name: str) -> list[ast.Call]:
    return [
        node
        for node in ast.walk(body)
        if isinstance(node, ast.Call) and _name_of(node.func) == name
    ]


def unexplained_job_steps(kinds: Any) -> list[str]:
    """``kinds`` as ``(dotted name, kind, model)``. A step pressed by a word the
    code works out as it runs is listed too: the reading can't see it."""
    return sorted(
        f"{dotted}.{step.code}"
        for dotted, kind, model in kinds
        for step in kind.lifecycle.actions
        if step.job_only
        and not step.follows
        and not step.inside
        and (model.__module__.split(".")[0], step.code) not in _pressed()
    )


def _binned(tree: ast.Module) -> Iterator[str]:
    """The record's own model of each ``RecordTypeSpec``: its first."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _name_of(node.func) == "RecordTypeSpec":
            models = node.args[3] if len(node.args) > 3 else None
            models = next((k.value for k in node.keywords if k.arg == "models"), models)
            if isinstance(models, ast.Tuple) and models.elts:
                texts = [
                    n.value
                    for n in ast.walk(models.elts[0])
                    if isinstance(n, ast.Constant) and isinstance(n.value, str)
                ]
                if texts:
                    yield texts[-1].rpartition(":")[2]


def _model_of(function: ast.AST, held: ast.AST, models: set[str]) -> str:
    """The one model ``held`` can be of, read in its function; ``""`` where the
    code doesn't make it certain."""
    if not isinstance(held, ast.Name):
        return ""
    sources: list[ast.AST] = []
    for node in ast.walk(function):
        if isinstance(node, ast.Assign):
            if any(_name_of(t) == held.id for t in node.targets):
                sources.append(node.value)
        elif isinstance(node, ast.AnnAssign) and _name_of(node.target) == held.id:
            sources.append(node.annotation)
        elif isinstance(node, ast.For) and _name_of(node.target) == held.id:
            sources.append(node.iter)
        elif isinstance(node, ast.arg) and node.arg == held.id and node.annotation:
            sources.append(node.annotation)
    found = {
        n.id
        for source in sources
        for n in ast.walk(source)
        if isinstance(n, ast.Name) and n.id in models
    }
    return found.pop() if len(found) == 1 else ""


def module_deletes(
    models: set[tuple[str, str]],
) -> tuple[dict[tuple[str, str], list[str]], dict[str, list[str]]]:
    """``(by (package, model), by package where no record kind is certain)``:
    where a package deletes by itself."""
    tied: dict[tuple[str, str], list[str]] = {}
    loose: dict[str, list[str]] = {}
    for package, path, tree in _trees():
        if package == "dotmac_kernel" and path.name == "doctype_resource.py":
            continue  # the framework's removal of lines, said under the parent
        known = {model for held, model in models if held == package}
        where = path.relative_to(ROOT / "packages").parts[2:]
        functions = [
            n
            for n in ast.walk(tree)
            if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)
        ]
        seen: set[int] = set()
        # inner functions first: the nearest one knows the name
        for function in reversed(functions):
            for node in ast.walk(function):
                if not isinstance(node, ast.Call) or id(node) in seen:
                    continue
                if _name_of(node.func) != "delete" or len(node.args) != 1:
                    continue
                arg = node.args[0]
                if isinstance(node.func, ast.Attribute) and _name_of(
                    node.func.value
                ) in ("db", "session"):
                    model = _model_of(function, arg, known)
                elif _name_of(arg) in known:  # ``delete(Model)``
                    model = _name_of(arg)
                else:
                    continue
                seen.add(id(node))
                line = f"{'/'.join(where)}:{node.lineno}"
                if model:
                    tied.setdefault((package, model), []).append(line)
                else:
                    loose.setdefault(package, []).append(line)
    return tied, loose


def _right(said: Any) -> str:
    return said if isinstance(said, str) else " and ".join(said)


def _held_by(table: Any, of_refs: dict[str, list[str]], dotted: str) -> str:
    """What the database keys and the optional references say refuses a removal."""
    import sqlalchemy as sa
    from dotmac_kernel.models import Base

    holders: set[str] = set(of_refs.get(dotted, ()))
    for other in Base.metadata.tables.values():
        for key in other.constraints:
            if (
                isinstance(key, sa.ForeignKeyConstraint)
                and key.referred_table is table
                and other is not table
                and (key.ondelete or "NO ACTION").upper() in ("RESTRICT", "NO ACTION")
            ):
                holders.add(other.name)
    if not holders:
        return f"{WORKED}the database keys: none holds it"
    return f"{WORKED}the keys: refused while {', '.join(sorted(holders))} hold it"


def _ending(life: Any) -> tuple[list[str], list[str]]:
    """The actions that lead to a last status, and those that lead back from one.
    Last: not running where the steps say which run, else left by no action."""
    states = {s for a in life.actions for s in (a.from_states)} | {
        a.to for a in life.actions if a.to
    }
    if life.running:
        last = states - set(life.running)
    else:
        last = states - {s for a in life.actions for s in a.from_states}
    ends = [a.code for a in life.actions if a.to in last]
    back = [
        a.code
        for a in life.actions
        if a.to and a.to not in last and set(a.from_states) & last
    ]
    return ends, back


def _undone(action: Any, life: Any, model: Any) -> str:
    from dotmac_kernel.record_actions import books

    if action.undone_by:
        return f"{SAID}{action.undone_by}"
    if action.reverses:
        return f"{WORKED}the step: it is the reversal"
    if action.to:
        for other in life.actions:
            if other is action or action.to not in other.from_states:
                continue
            if other.reverses or other.to in action.from_states:
                return f"{WORKED}the step {other.code}"
    elif not action.asks and not books(model, action.code):
        return f"{WORKED}the step: it changes no status and books nothing"
    return NOT_SAID


def _strict(kind: Any, table: Any, modules: tuple[Any, ...]) -> tuple[bool, set[str]]:
    """Whether the table holds money or is written by commands only, and the
    money table's own doors."""
    guarded, doors = False, set()
    for manifest in modules:
        for money in getattr(manifest, "money_tables", ()):
            if (
                money.status != "reference"
                and money.table == table.name
                and table.schema == f"mod_{manifest.short_code}"
            ):
                guarded = True
                doors.update(money.writers)
    return guarded or kind.written_by == "command", doors


def note_function(note: str) -> str:
    """The function a ``made_note`` begins with, as ``module:function;``."""
    head = note.partition(";")[0].strip()
    return head if _is_function(head) else ""


def made_note_problem(
    kind: Any, model: type, table: Any, modules: Any, owner: str
) -> str:
    """Why the function of a ``made_note`` cannot stand. It is said by hand, so
    it need not be seen to build the record: it is of the record's own package,
    exists and is used."""
    name = note_function(kind.made_note)
    if not name:
        return ""
    if _strict(kind, table, tuple(modules))[0]:
        return f"{kind.code}: {name} may not write {table.name}"
    wrong, body = _own_function(name, model, owner)
    if body is not None:
        wrong = _unused(name, body)
    return f"{kind.code}: {wrong}" if wrong else ""


def made_by_problems(
    kind: Any,
    model: type,
    table: Any,
    commands: dict[str, Any],
    modules: Any,
    actions: frozenset[str] = frozenset(),
    parent: tuple[type, tuple[str, ...]] | None = None,
) -> list[str]:
    """Why a name in ``made_by`` cannot stand. Which name creates a row is the
    record's own word; what is checked depends on the table.

    A function, as ``dotmac_x.module:function``, stands only on a table without
    money whose record is not written by commands only: it is in the record's
    own package, builds the record itself and is called somewhere. It says the
    record is made through it, whoever calls.

    A money table, and a record written by commands only: a command that
    declares the table among its ``writes``, or one of the table's ``writers``.

    Any other table also takes, checked to exist and no further, what belongs
    to the record's own module: a job, task or event handler; a declared action
    of a record or list; a public page that takes something, as
    ``module:METHOD /path``; a point the module, or a link that joins it,
    declares or fills. On a record with steps, a name that is a declared
    command is judged as one and never as an action, page or point of the same
    name. For an owned child
    (``parent=``), a command that writes the parent, or one the parent's own
    ``made_by`` names."""
    modules = tuple(modules)
    owner = next(
        (
            manifest.code
            for manifest in modules
            if table.name in getattr(manifest, "tables", ())
            and table.schema == f"mod_{manifest.short_code}"
        ),
        getattr(kind, "read", "").split(".")[0],
    )
    others: set[str] = set()
    listed: set[str] = set()
    pages: set[str] = set()
    points: set[str] = set()
    own_work: set[str] = set()
    own_pages: set[str] = set()
    own_points: set[str] = set()
    strict, doors = _strict(kind, table, modules)
    for manifest in modules:
        code = manifest.code
        listed.update(getattr(manifest, "commands", ()))
        work_here = {h.name for h in getattr(manifest, "event_handlers", ())}
        jobs_here = set()
        for work in (
            *getattr(manifest, "jobs", ()),
            *getattr(manifest, "tasks", ()),
        ):
            named = work.code.startswith(f"{code}.")
            jobs_here.add(work.code if named else f"{code}.{work.code}")
        work_here |= jobs_here
        pages_here = {
            f"{code}:{page.method} {page.path}"
            for page in getattr(manifest, "open_pages", ())
            if page.method != "GET"
        }
        points_here = {c.point for c in getattr(manifest, "contributions", ())}
        points_here.update(p.name for p in getattr(manifest, "extension_points", ()))
        others |= work_here
        pages |= pages_here
        points |= points_here
        joined = owner in getattr(manifest, "joins", ())
        if code == owner:
            own_work |= work_here
            own_pages |= pages_here
        if joined:
            own_work |= jobs_here
        if code == owner or joined:
            own_points |= points_here
    own_actions = {name for name in actions if name.split(".")[0] == owner}
    #: A command of a table without steps that holds no money may not name it,
    #: so a name there is never judged as a command.
    nameable = bool(kind.lifecycle.actions)
    wrong = []
    for name in kind.made_by:
        if name in commands and model in commands[name]:
            continue
        if _is_function(name):
            if strict:
                wrong.append(f"{kind.code}: {name} may not write {table.name}")
            elif problem := _function_problem(name, model, owner):
                wrong.append(f"{kind.code}: {problem}")
            continue
        if not strict:
            if name in own_work:
                continue
            if not nameable or (name not in commands and name not in listed):
                if name in own_actions | own_pages | own_points:
                    continue
            if parent is not None and (name in commands or name in listed):
                above, above_by = parent
                if above in commands.get(name, ()) or name in above_by:
                    continue
        if name in doors and kind.written_by != "command":
            continue
        if name in commands:
            wrong.append(f"{kind.code}: {name} does not write {table.name}")
        elif name in listed:
            wrong.append(f"{kind.code}: what {name} writes is not declared")
        elif name not in others | actions | pages | points:
            wrong.append(f"{kind.code}: nothing is named {name}")
        else:
            wrong.append(f"{kind.code}: {name} may not write {table.name}")
    return wrong


def as_loaded(modules: Any) -> list[Any]:
    """The composed modules and, of the links they name, those whose every module
    is composed: what an application loads, by the kernel's own reading."""
    from dotmac_kernel.modules import ModuleRegistry

    return ModuleRegistry._with_links(list(modules))


def _built_commands(declarations: Any) -> tuple[dict[str, set[type]], set[str]]:
    """Billing's commands that are built when the application is composed, asked
    of its factory with no ports, for this register only: nothing here runs one.
    The second set names those that declare no tables of their own, so they are
    taken to write every table of an account's money: for them a yes means only
    "a money command that may write it"."""
    if declarations is None or "billing" not in declarations.modules:
        return {}, set()
    from dotmac_billing.money_commands import (
        MONEY_MODELS,
        BillingPorts,
        billing_commands,
    )

    found = billing_commands(BillingPorts())
    every = set(MONEY_MODELS)
    return (
        {name: set(command.writes) for name, command in found.items()},
        {name for name, command in found.items() if set(command.writes) == every},
    )


def lifecycle_rows(
    declarations: Any = None,
) -> tuple[list[dict[str, str]], list[dict[str, str]], dict[str, list[str]]]:
    """One row per record kind, one per action, and the places where a module
    deletes by itself. The application must be loaded."""
    from dotmac_kernel import doctype
    from dotmac_kernel.doctype_resource import all_resources
    from dotmac_kernel.relationships import _dotted, declared_kinds

    from scripts.relationship_contract import _actions

    resources = {r.model.__kind__.code: r for r in all_resources()}
    line_of = {
        line.model.__kind__.code: r.model.__kind__
        for r in resources.values()
        for line in r.lines
    }
    kinds = declared_kinds()
    kinds_by_code = {code: kind for code, (kind, _) in doctype._KINDS.items()}
    seen_through = doctype.seen_through
    classes = {
        code: (model.__module__.split(".")[0], model.__name__)
        for code, (_, model) in doctype._KINDS.items()
    }
    models = {code: model for code, (_, model) in doctype._KINDS.items()}
    asked_by: dict[str, list[str]] = {}
    of_refs: dict[str, list[str]] = {}
    for kind, table in kinds.values():
        for action in kind.lifecycle.actions:
            for name in action.asks:
                if name.endswith(".create"):
                    asked_by.setdefault(name.rpartition(".")[0], []).append(
                        f"{kind.code}.{action.code}"
                    )
        for column in table.columns:
            said_of = doctype.field_of(column)
            if said_of is not None and said_of.of:
                of_refs.setdefault(said_of.of, []).append(table.name)
    binned = {(package, m) for package, _, tree in _trees() for m in _binned(tree)}
    tied, loose = module_deletes(set(classes.values()))
    deletes: dict[str, list[str]] = {k: list(v) for k, v in loose.items()}
    for (package, model), lines in tied.items():
        deletes.setdefault(package, []).extend(f"{line} ({model})" for line in lines)

    built, may_write = _built_commands(declarations)
    if lost := unexplained_job_steps(
        (_dotted(kind), kind, models[kind.code]) for kind, _ in kinds.values()
    ):
        raise ValueError(f"a job's step with no job, follows or inside: {lost}")
    rows, actions = [], []
    for code, (kind, table) in kinds.items():
        item = resources.get(code)
        life = kind.lifecycle
        parent = line_of.get(code)
        dotted = _dotted(kind)
        said = dict.fromkeys((name for name, _ in OPERATIONS), NOT_SAID)
        said["read"] = f"{WORKED}the kind: right {kind.read}"
        said["refused"] = _held_by(table, of_refs, dotted)

        if parent is not None:
            opened = sorted(
                {s for n, v in parent.lifecycle.open if n == f"lines:{code}" for s in v}
            )
            while_ = (
                f"in {', '.join([parent.lifecycle.start, *opened])}"
                if parent.lifecycle.actions
                else "always"
            )
            of = f"{WORKED}the lines of {parent.code}: "
            said["make"] = f"{of}added on its form, {while_}"
            said["change"] = f"{of}changed on its form, {while_}"
            said["remove"] = f"{of}removed with its record, or on its form {while_}"
            said["restore"] = f"{of}with its record"
        else:
            if item is not None and item.kind.create is not None:
                made = item.kind.declared.spec.action("create")
                right = kind.change if made is None else _right(made.permission)
                how = "the module's command" if item.own[0] else "the form"
                said["make"] = f"{WORKED}{how}: right {right}"
            elif dotted in asked_by:
                said["make"] = f"{WORKED}the step {', '.join(asked_by[dotted])}"
            elif item is not None:
                said["make"] = f"{WORKED}there being no form: the system or a command"
            # a kind the framework draws nothing for: how it is made isn't seen
            if item is not None and item.kind.change is None:
                said["change"] = (
                    f"{WORKED}there being no change form: refused on a form"
                )
            else:
                until = (
                    f"; every field in {life.start}, later what `open` names"
                    if life.actions
                    else ""
                )
                said["change"] = f"{WORKED}the change right {kind.change}{until}"

        if kind.fixed:
            said["change"] = f"{SAID}never: {kind.fixed}"
        ends = kind.ends
        if isinstance(ends, doctype.Kept) or (kind.fixed and not ends):
            why = ends.why if isinstance(ends, doctype.Kept) else kind.fixed
            said["remove"] = f"{SAID}never: {why}"
            said["restore"] = f"{SAID}never removed"
        elif isinstance(ends, doctype.RemovedOnly):
            said["remove"] = f"{SAID}only {ends.when}"
            said["restore"] = f"{SAID}never: removed for good"
        elif ends == doctype.BIN:
            said["remove"] = f"{SAID}the recycle bin, when nobody uses it"
            said["restore"] = f"{SAID}from the recycle bin"
        elif ends:
            said["remove"] = f"{SAID}the field {ends} ends it"
            said["restore"] = f"{SAID}by the field {ends}"
        elif classes[code] in binned:
            said["remove"] = f"{WORKED}the recycle bin"
            said["restore"] = f"{WORKED}the recycle bin"
        elif life.actions and parent is None:
            last, back = _ending(life)
            step = f"the step {', '.join(last)}; " if last else "the steps: "
            said["remove"] = f"{WORKED}{step}in {life.start}, the recycle bin"
            returns = f"the step {', '.join(back)}" if back else "no step leads back"
            said["restore"] = f"{WORKED}{returns}; from the bin if removed there"

        roads = "-"
        if kind.screen_only:
            roads = "screen only"
        elif kind.no_import or kind.no_export:
            roads = ", ".join(
                word
                for word, closed in (
                    ("no import", kind.no_import),
                    ("no export", kind.no_export),
                )
                if closed
            )
        if kind.made_by:
            if declarations is None:
                raise ValueError(f"{code}: made_by= needs the declarations to check")
            commands = dict(built)
            commands.update({c.name: set(c.writes) for c in declarations.commands})
            above = None
            if kind.parent:
                up = seen_through(table)[0][1]
                above = (
                    (models[up], kinds_by_code[up].made_by) if up in models else None
                )
            if wrong := made_by_problems(
                kind,
                models[code],
                table,
                commands,
                as_loaded(declarations.modules.values()),
                frozenset(_actions(declarations)),
                above,
            ):
                raise ValueError("; ".join(wrong))
            functions = [n for n in kind.made_by if _is_function(n)]
            doors = [n for n in kind.made_by if not _is_function(n)]
            by = f"made by {', '.join(doors)}" if doors else "made"
            if functions:
                others = (
                    "by a step of its own module that others call "
                    f"({', '.join(functions)})"
                )
                by = f"{by}, and {others}" if doors else f"{by} {others}"
            if may_write.intersection(kind.made_by):
                by = f"{by} (checked only as money commands that may write it)"
            formed = item is not None and item.kind.create is not None
            said["make"] = f"{said['make']}; also {by}" if formed else f"{SAID}{by}"
        unsaid = ""
        if name := note_function(kind.made_note):
            if declarations is None:
                raise ValueError(f"{code}: made_note= needs the declarations to check")
            if wrong := made_note_problem(
                kind,
                models[code],
                table,
                as_loaded(declarations.modules.values()),
                dotted.partition(".")[0],
            ):
                raise ValueError(wrong)
            by_hand = f"{BY_HAND}{kind.made_note}"
            said["make"] = (
                by_hand if said["make"] == NOT_SAID else f"{said['make']}; {by_hand}"
            )
        elif kind.made_note:
            # a reason alone closes nothing: the cell stays as it was
            unsaid = kind.made_note
        said = {name: value.replace("|", "/") for name, value in said.items()}
        owner = dotted.partition(".")[0]
        if wrong := [
            f"{dotted}.{a.code}: {problem}"
            for a in life.actions
            for name in a.inside
            if (problem := inside_problem(name, models[code], owner, a.code))
        ]:
            raise ValueError("; ".join(wrong))
        rows.append(
            {
                "kind": dotted,
                "owner": owner,
                "roads": roads,
                **said,
                "named": "yes" if kind.made_by else "",
                "why": unsaid.replace("|", "/"),
            }
        )
        actions += [
            {
                "action": f"{dotted}.{a.code}",
                "kind": dotted,
                "owner": owner,
                "undone": _undone(a, life, models[code]).replace("|", "/"),
                "inside": ", ".join(a.inside),
            }
            for a in life.actions
        ]
    return (
        sorted(rows, key=lambda r: r["kind"]),
        sorted(actions, key=lambda r: r["action"]),
        {k: sorted(v) for k, v in deletes.items()},
    )


def render_lifecycle(
    rows: list[dict[str, str]],
    actions: list[dict[str, str]],
    deletes: dict[str, list[str]],
) -> list[str]:
    heads = " | ".join(heading for _, heading in OPERATIONS)
    out = [
        "## What may be done with each record",
        "",
        f"{len(rows)} record kinds, {len(actions)} actions. Nothing refuses by"
        " these answers yet.",
        "",
        f"Make: {sum(bool(r['named']) for r in rows)} named by `made_by=`,"
        f" {sum(r['make'].startswith(BY_HAND) for r in rows)} said by hand,"
        f" {sum(r['make'] == NOT_SAID for r in rows)} not said.",
        "",
        f"| Record | {heads} | Roads closed |",
        "|" + "---|" * (len(OPERATIONS) + 2),
    ]
    out += [
        f"| `{r['kind']}` | "
        + " | ".join(r[name] for name, _ in OPERATIONS)
        + f" | {r['roads']} |"
        for r in rows
    ]
    if why := [r for r in rows if r["why"]]:
        out += ["", "What is said of makers the register can't name:", ""]
        out += [f"- `{r['kind']}`: {r['why']}" for r in why]
    out += ["", "## What undoes each action", "", "| Action | Undone by |", "|---|---|"]
    out += [f"| `{a['action']}` | {a['undone']} |" for a in actions]
    taken = [a for a in actions if a.get("inside")]
    if taken:
        out += [
            "",
            "## Steps another command takes",
            "",
            "Nobody is offered them; the function named takes them.",
            "",
            "| Action | Taken inside |",
            "|---|---|",
            *(f"| `{a['action']}` | `{a['inside']}` |" for a in taken),
        ]
    out += ["", "## Where a module deletes by itself", ""]
    out += [
        f"- `{package}`: " + ", ".join(f"`{line}`" for line in lines)
        for package, lines in sorted(deletes.items())
    ] or ["None."]
    return out
