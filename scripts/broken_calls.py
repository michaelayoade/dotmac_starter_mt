#!/usr/bin/env python3
"""A call, name or module that fails when the line is reached.

A method nobody wrote, a name that isn't imported, an argument the function
doesn't take and one it needs and isn't given all load without a word. The
repository's type checker (mypy) reads them without running anything. Only the
classes in ``KEPT`` are reported; wrong value types aren't, they aren't certain
to fail. ``UNSEEN`` and ``_Sources`` say what the checker can't see. There is
no allow file and
no stored baseline: a base is made from the base revision and handed in.

    python scripts/broken_calls.py [root]                every one
    python scripts/broken_calls.py [root] --out FILE     and keep them in FILE
    python scripts/broken_calls.py [root] --base FILE    only those FILE lacks
    python scripts/broken_calls.py [root] --tests        the cases instead:
        tests/ and packages/*/tests (the shared kit is product and read above)

Exit 0: none (none new). 1: some. 2: the check didn't complete.
The checker reads a copy without the ``# type: ignore`` comments. In that
copy ``active_contributions`` says, per extension point, the type the point
declares (``_type_points``).
"""

from __future__ import annotations

import argparse
import ast
import os
import re
import subprocess
import sys
import tempfile
from collections import Counter
from collections.abc import Iterable
from functools import partial
from pathlib import Path
from typing import Final

ROOT: Final = Path(__file__).resolve().parents[1]

#: mypy error codes that mean "this fails when it's reached".
KEPT: Final = frozenset(
    {
        "abstract",  # making an object of a class with a method not written
        "attr-defined",
        "call-arg",
        "import-not-found",
        "name-defined",
        "override",  # only a changed list of parameters, see _fails
        "used-before-def",
    }
)

#: (code, message pattern, why the checker can't see it). Each is a kind of
#: thing, never one place; a real fault of the same words is missed.
UNSEEN: Final[tuple[tuple[str, str, str], ...]] = (
    (
        "import-not-found",
        r'module named "(?!(?:app|dotmac_\w+|example_control|scripts|tools)\b)',
        "a library this interpreter doesn't have; only our own names are held",
    ),
    ("attr-defined", r'^"object" has no attribute', "the value is declared object"),
    (
        "attr-defined",
        r'^"(?:Base|type)" has no attribute',
        "declared only as some mapped class or some class",
    ),
    (
        "attr-defined",
        r'^"type\[\w+\]" has no attribute "__kind__"',
        "declare() puts it on the class",
    ),
    (
        "attr-defined",
        r'^"Result\[.*\]" has no attribute "rowcount"',
        "SQLAlchemy: a change returns a CursorResult",
    ),
    (
        "attr-defined",
        r'^"FromClause" has no attribute "(?:name|fullname|insert)"',
        "SQLAlchemy: a model's __table__ is a Table",
    ),
    (
        "attr-defined",
        r'^"(?:KeyedColumnElement\[.*\]|DefaultGenerator)" has no attribute '
        r'"(?:default|arg)"',
        "SQLAlchemy: a column and its scalar default",
    ),
    (
        "attr-defined",
        r'^"_AbstractLoad" has no attribute "strategy"',
        "SQLAlchemy: set on its subclasses",
    ),
    (
        "attr-defined",
        r'^"(?:AST|expr)" has no attribute',
        "a syntax node narrowed elsewhere",
    ),
)

_ATTACHED: Final = re.compile(r"^([A-Z]\w*)\.(\w+) *=(?!=)", re.MULTILINE)
_ON_CLASS: Final = re.compile(r'^"(?:type\[)?(\w+)\]?" has no attribute "(\w+)"')
_LINE: Final = re.compile(
    r"^(?P<file>[^:]+\.pyi?):(?P<line>\d+)(?::\d+)?: error: (?P<text>.*?)"
    r"  \[(?P<code>[a-z-]+)\]$"
)
_NUMBER: Final = re.compile(r"\b(on|at) line \d+")
_IGNORE: Final = re.compile(r"#\s*type:\s*ignore(\[[^\]]*\])?")
_DONE: Final = re.compile(
    r"^(?:Success: no issues found in (\d+) source files?"
    r"|Found \d+ errors? in \d+ files? \(checked (\d+) source files?\))$",
    re.MULTILINE,
)


class Incomplete(RuntimeError):
    """The checker didn't read everything: never a pass."""


def _fails(code: str, text: str) -> bool:
    if code not in KEPT:
        return False
    # Narrower types in an override don't fail; other parameters can.
    if code == "override" and not text.startswith("Signature of "):
        return False
    return not any(
        code == unseen and re.search(pattern, text) for unseen, pattern, _ in UNSEEN
    )


class _Sources:
    """Two things the checker can't see are read from the source itself."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self._attached: set[tuple[str, str]] | None = None

    def attached(self, text: str) -> bool:
        """``Model.lines = relationship(...)`` after the class body."""
        said = _ON_CLASS.match(text)
        if not said:
            return False
        if self._attached is None:
            self._attached = set()
            for pattern in ("packages/*/src/**/*.py", "app/**/*.py"):
                for path in self.root.glob(pattern):
                    self._attached.update(_ATTACHED.findall(path.read_text("utf-8")))
        return (said[1], said[2]) in self._attached

    def unpacked(self, file: str, line: int, text: str) -> bool:
        """``Total(*row, zero)``: the checker can't count an unpacked row."""
        if not text.startswith("Too many arguments"):
            return False
        tree = ast.parse((self.root / file).read_text("utf-8"))
        return any(
            isinstance(node, ast.Call)
            and node.lineno <= line <= (node.end_lineno or node.lineno)
            and any(isinstance(a, ast.Starred) for a in node.args)
            for node in ast.walk(tree)
        )


#: In cases only. (receiver pattern, names or None for any, why it's no fault).
UNSEEN_IN_CASES: Final[tuple[tuple[str, frozenset[str] | None, str], ...]] = (
    (r"stmt", None, "a syntax node narrowed elsewhere"),
    (r"Module", None, "a module loaded by path: its names aren't declared"),
    (r"\w+\?", None, "annotated with a value loaded by path: no type is declared"),
    (r"(?:Base)?Exception", None, "caught as a broad class: the one raised has it"),
    (
        r"(?:HTML)?Response",
        frozenset({"context", "template"}),
        "Starlette: a template's response is declared as a response",
    ),
    (
        r"FixtureFunctionDefinition",
        frozenset({"__wrapped__"}),
        "pytest: set by functools.update_wrapper",
    ),
    (
        r"Collection\[.*\]",
        frozenset({"clear", "update"}),
        "dictionaries of several kinds in one list; said or not by the order read",
    ),
    (
        r"type\[.*\]",
        frozenset({"__dataclass_params__"}),
        "set by the dataclass decorator",
    ),
)
_RECEIVER: Final = re.compile(
    r'^(?:"(?P<quoted>.*)"|(?P<bare>\w+\??)) has no attribute "(?P<name>\w+)"'
)
_MACRO: Final = re.compile(r"{%-?\s*(?:macro\s+|set\s+)(\w+)")
#: What a case may expect when the call itself is what's refused.
_REFUSES: Final = {
    "call-arg": {"TypeError", "ValidationError", "Exception", "BaseException"},
    "attr-defined": {"AttributeError", "Exception", "BaseException"},
}


def _library_bases() -> dict[str, tuple[object, ...]]:
    """A library declares a base class and hands out a subclass: an instance of
    each says which names there are. Without the library nothing is excused."""
    try:
        import sqlalchemy as sa
        from fastapi.routing import APIRoute
    except ImportError:
        return {}

    table = sa.Table("t", sa.MetaData(), sa.Column("id", sa.Integer))
    return {
        "FromClause": (table,),
        "Constraint": (
            sa.ForeignKeyConstraint(["id"], ["u.id"]),
            sa.UniqueConstraint("id"),
            sa.CheckConstraint("id > 0"),
        ),
        "TypeEngine": (sa.String(1), sa.DateTime(), sa.Numeric(1, 0)),
        "BaseRoute": (APIRoute("/", _library_bases),),
    }


class _Cases(_Sources):
    """What the checker can't see in a case, and why. ``written`` is the
    repository itself: templates aren't copied."""

    def __init__(self, root: Path, written: Path) -> None:
        super().__init__(root)
        self.written = written
        self.own: tuple[str, ...] = ()
        self.bases = _library_bases()
        self._macros: set[str] | None = None
        self._ports: tuple[set[str], set[str]] | None = None
        self._below: dict[str, set[str]] = {}
        self._files: dict[str, tuple[str, ast.Module]] = {}

    def _file(self, file: str) -> tuple[str, ast.Module]:
        if file not in self._files:
            text = (self.root / file).read_text("utf-8")
            self._files[file] = (text, ast.parse(text))
        return self._files[file]

    def _around(self, file: str, line: int) -> Iterable[ast.AST]:
        return (
            node
            for node in ast.walk(self._file(file)[1])
            if isinstance(node, ast.stmt)
            and node.lineno <= line <= (node.end_lineno or node.lineno)
        )

    def _meant(self, code: str, file: str, line: int) -> bool:
        """Under ``pytest.raises`` of what the fault would raise."""
        for node in self._around(file, line):
            if not isinstance(node, ast.With):
                continue
            for item in node.items:
                call = item.context_expr
                if not (
                    isinstance(call, ast.Call)
                    and ast.unparse(call.func) in ("pytest.raises", "raises")
                    and call.args
                ):
                    continue
                said = {
                    n.attr if isinstance(n, ast.Attribute) else n.id
                    for n in ast.walk(call.args[0])
                    if isinstance(n, ast.Name | ast.Attribute)
                }
                if said & _REFUSES.get(code, set()):
                    return True
        return False

    def _template_name(self, name: str) -> bool:
        if self._macros is None:
            self._macros = set()
            for pattern in ("packages/*/src/**/*.html", "templates/**/*.html"):
                for path in self.written.glob(pattern):
                    self._macros.update(_MACRO.findall(path.read_text("utf-8")))
        return name in self._macros

    def _port_has(self, port: str, name: str) -> bool:
        """Declared as a ``Protocol`` or a base class: the object behind it has
        more. The name must still be one a subclass, or for a ``Protocol`` some
        class of ours, gives its objects."""
        if self._ports is None:
            ports: set[str] = set()
            names: set[str] = set()
            for path in self.root.rglob("*.py"):
                for node in ast.walk(ast.parse(path.read_text("utf-8"))):
                    if not isinstance(node, ast.ClassDef):
                        continue
                    for base in node.bases:
                        self._below.setdefault(
                            ast.unparse(base).split(".")[-1], set()
                        ).update(
                            n.target.id if isinstance(n, ast.AnnAssign) else n.name
                            for n in node.body
                            if isinstance(n, ast.FunctionDef)
                            or (
                                isinstance(n, ast.AnnAssign)
                                and isinstance(n.target, ast.Name)
                            )
                        )
                    if any(
                        ast.unparse(b).split(".")[-1] == "Protocol" for b in node.bases
                    ):
                        ports.add(node.name)
                        continue
                    for inner in ast.walk(node):
                        if isinstance(inner, ast.FunctionDef | ast.AsyncFunctionDef):
                            names.add(inner.name)
                        elif isinstance(inner, ast.Assign | ast.AnnAssign):
                            targets = getattr(inner, "targets", None)
                            for target in targets or [inner.target]:
                                if isinstance(target, ast.Name):
                                    names.add(target.id)
                                elif isinstance(target, ast.Attribute):
                                    names.add(target.attr)
            self._ports = (ports, names)
        if name in self._below.get(port, ()):
            return True  # declared as the base; the one handed out has it
        return port in self._ports[0] and name in self._ports[1]

    def _other_version(self, file: str, text: str) -> bool:
        """A library's argument, in a file written for its other versions."""
        said = re.search(r'for "Depends"$', text)
        return bool(said) and "fastapi.__version__" in self._file(file)[0]

    def _rebound(self, file: str, text: str) -> bool:
        """``invoke = with_reader(invoke)``: the file's own callable stands
        under the name, and the checker keeps the first one's parameters."""
        said = re.search(r' for "(\w+)"', text)
        return bool(said) and any(
            isinstance(target, ast.Name) and target.id == said[1]
            for node in self._file(file)[1].body
            if isinstance(node, ast.Assign)
            for target in node.targets
        )

    def excused(self, code: str, file: str, line: int, text: str) -> bool:
        if self._meant(code, file, line):
            return True
        if code == "call-arg":
            return self._other_version(file, text) or self._rebound(file, text)
        said = _RECEIVER.match(text)
        if code != "attr-defined" or not said:
            return False
        receiver = said["quoted"] or said["bare"]
        name = said["name"]
        for node in self._around(file, line):
            # Putting a name on an object doesn't fail; reading it can.
            if any(
                isinstance(t, ast.Attribute)
                and isinstance(t.ctx, ast.Store)
                and t.attr == name
                for target in getattr(node, "targets", ())
                for t in ast.walk(target)
            ):
                return True
        for pattern, names, _ in UNSEEN_IN_CASES:
            if re.fullmatch(pattern, receiver) and (names is None or name in names):
                return True
        if receiver in ("Record", "type[Record]", "type[Base]", "type[object]"):
            # A kind's fields are put on the class made for it.
            return "dotmac_records" not in self._file(file)[0]
        text_of_file, tree = self._file(file)
        if any(
            isinstance(n, ast.ClassDef) and n.name == receiver for n in tree.body
        ) and re.search(
            rf'\.{name}\b[^=\n]*=(?!=)|__setattr__\(\w+, "{name}"', text_of_file
        ):
            return True  # the case's own class, given the name after it is made
        if self._port_has(receiver.split("[")[0], name):
            return True
        base = receiver.split("[")[0]
        if any(hasattr(one, name) for one in self.bases.get(base, ())):
            return True
        if base == "TemplateModule":
            return self._template_name(name)
        if receiver.startswith(("def ", "Callable[")):
            # State a case keeps on its own function; an application under test.
            return name in ("state", "dependency_overrides") or bool(
                re.search(rf"\.{name}(?::[^=\n]+)? *=(?!=)", self._file(file)[0])
            )
        return False


def normalise(output: str, root: Path = ROOT, cases: _Cases | None = None) -> list[str]:
    """mypy's lines as ``file [code] text``, sorted, without line numbers."""
    sources = _Sources(root)
    found = []
    for line in output.splitlines():
        match = _LINE.match(line)
        if not match or not _fails(match["code"], match["text"]):
            continue
        file, code, said = match["file"], match["code"], match["text"]
        if code == "attr-defined" and sources.attached(said):
            continue
        if code == "call-arg" and sources.unpacked(file, int(match["line"]), said):
            continue
        if cases and file.startswith(cases.own):
            if cases.excused(code, file, int(match["line"]), said):
                continue
        text = _NUMBER.sub(r"\1 another line", said)
        found.append(f"{file} [{code}] {text}")
    return sorted(found)


def new_against(found: Iterable[str], base: Iterable[str]) -> list[str]:
    """What ``base`` lacks; a second finding of the same words is new."""
    return sorted((Counter(found) - Counter(base)).elements())


def _copy(root: Path, into: Path) -> None:
    """The sources with every ignore comment blanked: a line can't be hidden
    from this check. Line numbers stay."""
    for top in [*root.glob("packages/*/src"), root / "app"]:
        for path in top.rglob("*"):
            if path.suffix not in (".py", ".pyi") and path.name != "py.typed":
                continue
            copy = into / path.relative_to(root)
            copy.parent.mkdir(parents=True, exist_ok=True)
            text = path.read_text(encoding="utf-8")
            copy.write_text(_IGNORE.sub("#", text), encoding="utf-8")


#: Entry types that only carry something else; its type is declared nowhere.
_CARRIERS: Final = frozenset({"Check", "Partner", "object"})
_GIVEN: Final = "def active_contributions("


class _Module:
    """What one file of the copy names: its own classes and text constants,
    and what it imports from our modules."""

    def __init__(self, name: str, path: Path) -> None:
        self.name, self.path = name, path
        self.tree = ast.parse(path.read_text(encoding="utf-8"))
        self.classes: set[str] = set()
        self.texts: dict[str, str] = {}
        self.imports: dict[str, tuple[str, str]] = {}  # name -> module, name
        self.modules: dict[str, str] = {}  # name -> module
        parts = name.split(".")
        package = parts if path.name == "__init__.py" else parts[:-1]
        for node in ast.walk(self.tree):
            if isinstance(node, ast.ClassDef):
                self.classes.add(node.name)
            elif isinstance(node, ast.Assign | ast.AnnAssign):
                value = node.value
                if isinstance(value, ast.Constant) and isinstance(value.value, str):
                    targets = getattr(node, "targets", None) or [node.target]
                    for target in targets:
                        if isinstance(target, ast.Name):
                            self.texts[target.id] = value.value
            elif isinstance(node, ast.ImportFrom):
                source = node.module or ""
                if node.level:
                    above = package[: len(package) - node.level + 1]
                    source = ".".join([*above, *([source] if source else [])])
                for alias in node.names:
                    local = alias.asname or alias.name
                    self.imports[local] = (source, alias.name)
                    self.modules[local] = f"{source}.{alias.name}"
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.asname:
                        self.modules[alias.asname] = alias.name


def _named(
    modules: dict[str, _Module], module: _Module, node: ast.expr
) -> tuple[_Module, str] | None:
    """Where the thing ``node`` names is defined, followed through imports."""
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
        found = modules.get(module.modules.get(node.value.id, ""))
        if found is None:
            return None
        module, name = found, node.attr
    elif isinstance(node, ast.Name):
        name = node.id
    else:
        return None
    for _ in range(8):
        if name in module.classes or name in module.texts:
            return module, name
        source, name_there = module.imports.get(name, ("", ""))
        found = modules.get(source)
        if found is None:
            return None
        module, name = found, name_there
    return None


def _text(
    modules: dict[str, _Module], module: _Module, node: ast.expr | None
) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    found = None if node is None else _named(modules, module, node)
    return None if found is None else found[0].texts.get(found[1])


def _calls(module: _Module, name: str) -> list[ast.Call]:
    return [
        node
        for node in ast.walk(module.tree)
        if isinstance(node, ast.Call)
        and getattr(node.func, "id", getattr(node.func, "attr", None)) == name
    ]


def _argument(call: ast.Call, position: int, name: str) -> ast.expr | None:
    if len(call.args) > position:
        return call.args[position]
    return next((k.value for k in call.keywords if k.arg == name), None)


def _point_types(modules: dict[str, _Module]) -> dict[str, tuple[str, str]]:
    """``point -> (module, class)`` from each ``ExtensionPoint(name, type)``.
    A point said twice with two types says none."""
    said: dict[str, set[tuple[str, str] | None]] = {}
    for module in modules.values():
        for call in _calls(module, "ExtensionPoint"):
            point = _text(modules, module, _argument(call, 0, "name"))
            entry = _argument(call, 1, "entry_type")
            if point is None or entry is None:
                continue
            found = _named(modules, module, entry)
            kind = None
            if found and found[1] in found[0].classes and found[1] not in _CARRIERS:
                kind = (found[0].name, found[1])
            said.setdefault(point, set()).add(kind)
    types = {}
    for point, kinds in said.items():
        kind = next(iter(kinds))
        if len(kinds) == 1 and kind is not None:
            types[point] = kind
    return types


def _type_points(copy: Path) -> None:
    """``active_contributions`` returns ``tuple[object, ...]``; the real type
    stands at each point's declaration. In the copy only, one overload per point
    says it, and a call naming its point by a constant is given the word
    itself. A ``Partner`` or ``Check`` point stays ``object``."""
    kernel = copy / "packages/dotmac-kernel/src/dotmac_kernel/contributions.py"
    if not kernel.is_file():
        return
    modules: dict[str, _Module] = {}
    for top in [*copy.glob("packages/*/src"), copy / "app"]:
        base = copy if top == copy / "app" else top
        for path in top.rglob("*.py"):
            parts = list(path.relative_to(base).with_suffix("").parts)
            if parts[-1] == "__init__":
                parts.pop()
            name = ".".join(parts)
            try:
                modules[name] = _Module(name, path)
            except SyntaxError:
                continue  # the checker says it, and the check is not completed
    types = _point_types(modules)
    if not types:
        return
    for module in modules.values():
        edits = []
        for call in _calls(module, "active_contributions"):
            given = _argument(call, 0, "point")
            point = _text(modules, module, given)
            if given is not None and point in types:
                edits.append((given, point))
        if not edits:
            continue
        lines = module.path.read_bytes().split(b"\n")
        edits.sort(key=lambda e: (e[0].lineno, e[0].col_offset), reverse=True)
        for node, point in edits:
            first, last = node.lineno - 1, (node.end_lineno or node.lineno) - 1
            joined = (
                lines[first][: node.col_offset]
                + repr(point).encode()
                + lines[last][node.end_col_offset :]
            )
            lines[first : last + 1] = [joined] + [b""] * (last - first)
        module.path.write_bytes(b"\n".join(lines))
    text = kernel.read_text(encoding="utf-8")
    head, found, tail = text.partition(f"\n{_GIVEN}")
    if not found:
        raise Incomplete(f"{_GIVEN}...) is not there to be typed")
    imports, overloads = [], []
    for number, (point, (source, name)) in enumerate(sorted(types.items())):
        imports.append(f"    from {source} import {name} as _Entry{number}")
        overloads.append(
            f"@_overload\ndef active_contributions(point: _Literal[{point!r}])"
            f' -> "tuple[_Entry{number}, ...]": ...'
        )
    overloads.append(
        "@_overload\ndef active_contributions(point: str) -> tuple[object, ...]: ..."
    )
    added = "\n".join(
        [
            "from typing import Literal as _Literal",
            "from typing import overload as _overload",
            "from typing import TYPE_CHECKING",
            "",
            "if TYPE_CHECKING:",
            *imports,
            "",
            *overloads,
        ]
    )
    kernel.write_text(f"{head}\n{added}\n{_GIVEN}{tail}", encoding="utf-8")


#: Where a package's own cases stand in the copy: their folder's name has a
#: hyphen, and fourteen of them have a ``conftest.py``.
_PACKAGE_CASES: Final = "_cases"
#: Folders a case puts on ``sys.path`` to import from by the bare name.
_ON_PATH: Final = ("scripts", "tools/app_check")
_BARE: Final = re.compile(
    r"^(?P<indent>[ \t]*)(?:from (?P<source>\w+)(?P<names>[ .])"
    r"|import (?P<module>\w+)(?P<alias> as \w+)?[ \t]*$)",
    re.MULTILINE,
)


def _cases_of(name: str) -> str:
    return f"{_PACKAGE_CASES}/{name.replace('-', '_')}"


def _modules(folder: Path) -> set[str]:
    if not folder.is_dir():
        return set()
    return {
        p.stem
        for p in folder.iterdir()
        if p.suffix == ".py" or (p.is_dir() and p.name.isidentifier())
    } - {"__init__", "__pycache__"}


def _write(copy: Path, path: str, text: str) -> None:
    (copy / path).parent.mkdir(parents=True, exist_ok=True)
    (copy / path).write_text(_IGNORE.sub("#", text), encoding="utf-8")


def _full_name(near: dict[str, str], said: re.Match[str]) -> str:
    """``said``, a bare import, with the one full name of what it means."""
    name = said["source"] or said["module"]
    if name not in near or name in sys.stdlib_module_names:
        return said[0]
    parent = near[name].replace("/", ".")
    if said["source"]:
        return f"{said['indent']}from {parent}.{name}{said['names']}"
    return f"{said['indent']}from {parent} import {name}{said['alias'] or ''}"


def _copy_cases(root: Path, into: Path) -> list[str]:
    """The cases, beside the product's copy. A bare import of a neighbour or of
    a script is written with the module's one full name."""
    folders = {"tests": root / "tests"}
    for folder in sorted(root.glob("packages/*/tests")):
        folders[_cases_of(folder.parent.name)] = folder
    on_path = {name: path for path in _ON_PATH for name in _modules(root / path)}

    for top in ("example_control", "scripts", "tools"):
        for path in (root / top).rglob("*.py"):
            _write(into, str(path.relative_to(root)), path.read_text("utf-8"))
    if (root / "conftest.py").is_file():
        _write(into, "conftest.py", (root / "conftest.py").read_text("utf-8"))

    for place, folder in folders.items():
        for path in sorted(folder.rglob("*.py")):
            relative = path.relative_to(folder)
            near = dict(on_path)
            # pytest puts a case's own folder and its rootdir on the path.
            for above in (folder, path.parent):
                inside = [place, *above.relative_to(folder).parts]
                near.update({n: "/".join(inside) for n in _modules(above)})

            text = _BARE.sub(partial(_full_name, near), path.read_text("utf-8"))
            _write(into, f"{place}/{relative}", text)
    for place in folders:
        if place != "tests" and (into / place).is_dir():
            (into / place / "__init__.py").touch()
    return [place for place in folders if (into / place).is_dir()]


def _where(line: str) -> str:
    """A finding in the copy, said with the case's place in the repository."""
    if not line.startswith(f"{_PACKAGE_CASES}/"):
        return line
    _, package, rest = line.split("/", 2)
    return f"packages/{package.replace('_', '-')}/tests/{rest}"


def unconfirmed(root: Path) -> list[str]:
    """A direct command of an action that shows a worked-out answer first and
    never reaches ``confirm_worked``: every confirmed press ends in an error.
    A command that is no plain function (a declared one, a made one) is left to
    the shared part, which confirms it."""
    trees: dict[str, tuple[Path, ast.Module]] = {}
    for source in (*sorted(root.glob("packages/*/src")), root):
        folder = source / "app" if source == root else source
        for path in sorted(folder.rglob("*.py")):
            name = ".".join(path.relative_to(source).with_suffix("").parts)
            trees[name.removesuffix(".__init__")] = (path, ast.parse(path.read_bytes()))
    functions: dict[str, dict[str, list[ast.AST]]] = {}
    imported: dict[str, dict[str, tuple[str, str]]] = {}
    for module, (_, tree) in trees.items():
        defs, names = functions.setdefault(module, {}), imported.setdefault(module, {})
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                defs.setdefault(node.name, []).append(node)
            elif isinstance(node, ast.ImportFrom) and node.module:
                for one in node.names:
                    names[one.asname or one.name] = (node.module, one.name)

    def meant(module: str, node: ast.expr) -> tuple[str, str] | None:
        """``(module, function)`` that a name or ``module.name`` stands for."""
        if isinstance(node, ast.Name):
            where, name = module, node.id
        elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            found = imported[module].get(node.value.id)
            if found is None:
                return None
            where, name = ".".join(found), node.attr
        else:
            return None
        seen: set[tuple[str, str]] = set()
        while (where, name) not in seen and where in functions:
            seen.add((where, name))
            if name in functions[where]:
                return where, name
            where, name = imported[where].get(name, (where, name))
        return None

    def confirms(start: tuple[str, str]) -> bool:
        """Also true where the context is handed to what can't be followed (a
        port, a looked-up function): that isn't judged."""
        waiting, seen = [start], {start}
        while waiting:
            module, name = waiting.pop()
            for body in functions[module][name]:
                for node in ast.walk(body):
                    if not isinstance(node, ast.Call):
                        continue
                    called = getattr(node.func, "id", getattr(node.func, "attr", ""))
                    if called == "confirm_worked":
                        return True
                    found = meant(module, node.func)
                    if found is None and any(
                        isinstance(one, ast.Name) and one.id == "ctx"
                        for one in node.args
                    ):
                        return True
                    if found is not None and found not in seen:
                        seen.add(found)
                        waiting.append(found)
        return False

    said = []
    for module, (path, tree) in trees.items():
        for node in ast.walk(tree):
            if not (
                isinstance(node, ast.Call)
                and getattr(node.func, "id", "") == "action"
                and len(node.args) > 3
                and any(k.arg == "works_out" for k in node.keywords)
            ):
                continue
            command = meant(module, node.args[3])
            if command is not None and not confirms(command):
                said.append(
                    f"{path.relative_to(root).as_posix()} {command[1]}: "
                    "never confirms the answer it showed [unconfirmed]"
                )
    return sorted(said)


def check(root: Path, cache: Path, tests: bool = False) -> list[str]:
    with tempfile.TemporaryDirectory(prefix="broken-calls-src-") as temporary:
        copy = Path(temporary).resolve()
        _copy(root, copy)
        _type_points(copy)
        if not tests:
            return sorted([*_read(copy, cache), *unconfirmed(root)])
        places = _copy_cases(root, copy)
        cases = _Cases(copy, root)
        cases.own = (*(f"{place}/" for place in places), "conftest.py")
        found = _read(copy, cache, places, cases)
        # Product findings on the way are the product mode's to say.
        own = (*(f"{place}/" for place in places), "conftest.py ")
        return sorted(_where(line) for line in found if line.startswith(own))


def _read(
    root: Path, cache: Path, places: Iterable[str] = (), cases: _Cases | None = None
) -> list[str]:
    sources = sorted(p for p in root.glob("packages/*/src") if p.is_dir())
    targets = [
        folder
        for source in sources
        for folder in sorted(source.iterdir())
        if folder.is_dir() and folder.name.startswith("dotmac_")
    ]
    if (root / "app").is_dir():
        targets.append(root / "app")
    if places:
        # The product is followed from the cases' imports.
        targets = [root / place for place in places]
        if (root / "conftest.py").is_file():
            targets.append(root / "conftest.py")
    if not targets:
        raise Incomplete(f"nothing to read under {root}")
    command = [
        sys.executable,
        "-m",
        "mypy",
        f"--config-file={os.devnull}",  # the same settings on head and base
        "--python-version=3.12",
        "--explicit-package-bases",
        "--check-untyped-defs",
        # a name used again for another kind of thing is not a fault
        "--local-partial-types",
        "--allow-redefinition-new",
        "--show-error-codes",
        "--no-pretty",
        "--no-color-output",
        "--hide-error-context",
        f"--cache-dir={cache}",
        *(str(t.relative_to(root)) for t in targets),
    ]
    environment = dict(os.environ)
    environment["MYPYPATH"] = os.pathsep.join(str(p) for p in [*sources, root])
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    run = subprocess.run(
        command,
        cwd=root,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    done = _DONE.search(run.stdout)
    if run.returncode not in (0, 1) or not done:
        said = (run.stdout + run.stderr).strip().splitlines()[-15:]
        raise Incomplete("\n".join([f"mypy exit {run.returncode}", *said]))
    return normalise(run.stdout, root, cases)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("root", nargs="?", type=Path, default=ROOT)
    parser.add_argument("--base", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--cache-dir", type=Path)
    parser.add_argument("--tests", action="store_true", help="read the cases")
    args = parser.parse_args(argv)
    try:
        base = None
        if args.base is not None:
            base = args.base.read_text(encoding="utf-8").splitlines()
        with tempfile.TemporaryDirectory(prefix="broken-calls-") as temporary:
            cache = (args.cache_dir or Path(temporary)).resolve()
            found = check(args.root.resolve(), cache, args.tests)
        if args.out is not None:
            args.out.write_text("".join(f"{line}\n" for line in found), "utf-8")
    except (Incomplete, OSError) as fault:
        what = "broken cases" if args.tests else "broken calls"
        print(f"{what}: NOT checked: {fault}")
        return 2
    shown = found if base is None else new_against(found, base)
    for line in shown:
        print(line)
    what = "broken cases" if args.tests else "broken calls"
    counted = f"{len(found)}" if base is None else f"{len(found)}, new {len(shown)}"
    print(f"{what}: {counted}")
    return 1 if shown else 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
