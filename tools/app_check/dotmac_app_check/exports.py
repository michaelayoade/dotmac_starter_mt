"""What only the Exports job asks: who writes a file, what a name may drop on,
whether the export gate is really called, and who still gives it columns.

Nothing here imports or runs the app, and nothing here knows an app's names.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field

_Function = ast.FunctionDef | ast.AsyncFunctionDef
_Definition = (*_Function.__args__, ast.ClassDef)

_SHEET_MIME = re.compile(
    r"text/csv|text/tab-separated-values|spreadsheetml|application/vnd\.ms-excel"
)
#: Calls that answer a request with a file.
_ANSWERS = frozenset(
    {"Response", "StreamingResponse", "PlainTextResponse", "FileResponse"}
)
#: Calls that keep a file or hand it on.
_KEEPS = frozenset(
    {
        "upload", "upload_file", "put_object", "store", "save", "save_file",
        "send_file", "write", "write_bytes", "write_text", "writestr", "open",
        "NamedTemporaryFile", "mkstemp", "attach", "add_attachment", "write_pdf",
        "unlink", "delete_file", "delete_object",
    }
)  # fmt: skip
_STARTS = frozenset(
    {"delay", "apply_async", "send_task", "add_task", "create_task", "enqueue"}
)
#: `upload`, `stage_upload`, `upload_file`; not a thing named for uploading.
_UPLOADS = re.compile(r"(^|_)upload(_file|_object|_bytes)?$")
_BUFFERS = frozenset({"encode", "BytesIO", "StringIO"})


def _types(call: ast.Call) -> list[ast.expr]:
    """The arguments that only say what a thing is; a writer there is not used."""
    name = _last(call)
    if name in {"isinstance", "issubclass"}:
        return call.args[1:]
    return call.args[:1] if name == "cast" else []


#: What a function is given about a file it keeps or sends.
_FILE_WORDS = frozenset(
    {"content_type", "media_type", "mimetype", "mime_type", "original_filename"}
)
_HANDED = re.compile(_SHEET_MIME.pattern + r"|application/pdf")
_SEPARATORS = frozenset({",", ";", "\t", "|"})
_SHEET_NAME = re.compile(r"\.(csv|tsv|xlsx|xls)\b")
#: Methods that write a sheet, whoever's table they are called on.
_SHEET_METHODS = frozenset(
    {"to_csv", "to_excel", "write_csv", "write_excel", "ExcelWriter"}
)
#: Calls whose arguments are still a literal table of names.
_TABLES = frozenset({"dict", "frozenset", "MappingProxyType", "tuple", "list", "set"})


def resolve(
    dotted: str, module: str, bound: dict[str, str], reexports: dict[str, str]
) -> str:
    """A called name as what it was imported from, through the app's re-exports."""
    first, _, rest = dotted.partition(".")
    if not first:
        return ""
    full = bound.get(first, f"{module}.{first}")
    full = f"{full}.{rest}" if rest else full
    # Bounded: a name passed on through more steps than this is not followed.
    for _ in range(8):
        parts = full.split(".")
        for end in range(len(parts), 1, -1):
            if target := reexports.get(".".join(parts[:end])):
                full = ".".join([target, *parts[end:]])
                break
        else:
            break
    return full


def _dotted(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        owner = _dotted(node.value)
        return f"{owner}.{node.attr}" if owner else node.attr
    return ""


def _last(call: ast.Call) -> str:
    func = call.func
    if isinstance(func, ast.Attribute):
        return func.attr
    return func.id if isinstance(func, ast.Name) else ""


def _text(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


@dataclass
class Module:
    """One file, as far as these questions need it."""

    path: str
    name: str
    bound: dict[str, str]
    tree: ast.Module
    #: Module-level names that hold a spreadsheet media type.
    media: frozenset[str] = frozenset()


def _not_used(whole: ast.AST) -> set[int]:
    """The nodes that only name a type: annotations and what ``isinstance`` asks."""
    named: list[ast.AST] = []
    for n in ast.walk(whole):
        if isinstance(n, ast.arg | ast.AnnAssign) and n.annotation is not None:
            named.append(n.annotation)
        elif isinstance(n, _Function) and n.returns is not None:
            named.append(n.returns)
        elif isinstance(n, ast.Call):
            named += _types(n)
    return {id(x) for n in named for x in ast.walk(n)}


def _held(node: ast.AST) -> list[ast.expr]:
    """What a node puts somewhere to be called later."""
    if isinstance(node, ast.Dict):
        return node.values
    if isinstance(node, ast.List | ast.Set | ast.Tuple):
        return node.elts
    if isinstance(node, ast.arguments):
        return [*node.defaults, *(d for d in node.kw_defaults if d is not None)]
    if isinstance(node, ast.BoolOp):
        return node.values
    if isinstance(node, ast.IfExp):
        return [node.body, node.orelse]
    if isinstance(node, ast.Return) and node.value is not None:
        return [node.value]
    return []


def _has_newline(node: ast.AST) -> bool:
    return "\n" in (_text(node) or "")


def _puts_lines_together(node: ast.AST) -> bool:
    """`"\n".join(lines)`, or a line end added to joined cells."""
    if isinstance(node, ast.Call):
        func = node.func
        return (
            isinstance(func, ast.Attribute)
            and func.attr == "join"
            and _has_newline(func.value)
        )
    if not isinstance(node, ast.BinOp | ast.JoinedStr):
        return False
    parts = list(ast.walk(node))
    return any(map(_has_newline, parts)) and any(
        isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and n.func.attr == "join"
        and _text(n.func.value) in _SEPARATORS
        for n in parts
    )


def _holds_sheet_media(value: ast.AST) -> bool:
    """A value written down that carries a sheet media type, not one computed."""
    if isinstance(value, ast.Call) and _last(value) not in _TABLES:
        return False
    return any(_SHEET_MIME.search(_text(n) or "") for n in ast.walk(value))


def media_names(tree: ast.Module) -> frozenset[str]:
    """Every name, of any scope, given a sheet media type: a constant, a typed
    one, a table of them, a class attribute or a parameter's default."""
    found: set[str] = set()

    def note(target: ast.AST, owner: str) -> None:
        if name := _dotted(target):
            found.add(name)
            if owner:
                found.add(f"{owner}.{name}")

    def visit(node: ast.AST, owner: str) -> None:
        if isinstance(node, ast.Assign) and _holds_sheet_media(node.value):
            for target in node.targets:
                note(target, owner)
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            if _holds_sheet_media(node.value):
                note(node.target, owner)
        elif isinstance(node, ast.arguments):
            given = [*node.posonlyargs, *node.args]
            pairs = list(zip(given[::-1], node.defaults[::-1], strict=False))
            pairs += zip(node.kwonlyargs, node.kw_defaults, strict=True)
            for arg, default in pairs:
                if default is not None and _holds_sheet_media(default):
                    found.add(arg.arg)
        inside = node.name if isinstance(node, ast.ClassDef) else owner
        for child in ast.iter_child_nodes(node):
            visit(child, inside)

    visit(tree, "")
    return frozenset(found)


def _is_dead(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.If | ast.While)
        and isinstance(node.test, ast.Constant)
        and not node.test.value
    )


def _live(node: ast.AST) -> Iterator[ast.AST]:
    """The nodes that can run: not the body of ``if False``."""
    yield node
    if _is_dead(node):
        for child in node.orelse:
            yield from _live(child)
        return
    for child in ast.iter_child_nodes(node):
        yield from _live(child)


@dataclass
class Exports:
    """The patterns of the Exports job, and what the app's own code says."""

    writers: re.Pattern
    xml: re.Pattern
    gate: re.Pattern
    reexports: dict[str, str] = field(default_factory=dict)
    #: Dotted names of app definitions that keep, send or write a file.
    hot: set[str] = field(default_factory=set)
    #: Dotted names of app definitions whose files come from the gate.
    fed: set[str] = field(default_factory=set)
    #: Dotted names, across the app, that hold a sheet media type.
    media: set[str] = field(default_factory=set)
    #: What was already worked out, by node: the matcher asks again and again.
    _known: dict[tuple[str, int], tuple[ast.AST, object]] = field(default_factory=dict)

    def _once(self, what: str, node: ast.AST, work):
        key = (what, id(node))
        if key not in self._known:
            # The node is kept: a freed one's id is given to the next one parsed.
            self._known[key] = (node, work())
        return self._known[key][1]

    def called(self, node: ast.AST, module: Module) -> frozenset[str]:
        return self._once(
            "called",
            node,
            lambda: frozenset(
                self._full(n, module) for n in ast.walk(node) if isinstance(n, ast.Call)
            ),
        )

    @classmethod
    def read(cls, signature: dict) -> Exports:
        return cls(
            re.compile(signature["writers"]),
            re.compile(signature["xml"]),
            re.compile(signature["gate"]),
        )

    def _full(self, call: ast.Call, module: Module) -> str:
        return resolve(_dotted(call.func), module.name, module.bound, self.reexports)

    def _sheet_typed(self, call: ast.Call, module: Module) -> bool:
        """Told it answers with a spreadsheet, whatever the call is named."""
        return any(
            _SHEET_MIME.search(_text(n) or "") or self._names_media(n, module)
            for k in call.keywords
            if k.arg == "media_type"
            for n in ast.walk(k.value)
        )

    def declares(self, node: ast.ClassDef, module: Module) -> bool:
        """A class that is a writer, keeps one, or answers as a spreadsheet."""
        if any(self._is_writer(base, module) for base in node.bases):
            return True
        own = [s for s in node.body if not isinstance(s, _Definition)]
        for statement in own:
            if not isinstance(statement, ast.Assign | ast.AnnAssign):
                continue
            targets = (
                statement.targets
                if isinstance(statement, ast.Assign)
                else [statement.target]
            )
            value = statement.value
            if value is None or not any(_dotted(t) == "media_type" for t in targets):
                continue
            if _SHEET_MIME.search(_text(value) or "") or self._names_media(
                value, module
            ):
                return True
        skip = _not_used(node)
        return any(
            self._is_writer(value, module)
            for statement in own
            for n in ast.walk(statement)
            if id(n) not in skip
            for value in _held(n)
        )

    def prints_only(
        self, node: ast.AST | None, names: Iterable[str], module: Module
    ) -> bool:
        """Named for a PDF, and nothing in it is a sheet: the PDF job's."""
        if not isinstance(node, _Definition) or not all(
            "pdf" in name.lower() for name in names
        ):
            return False
        if self.writes("all", lambda: list(ast.walk(node)), node, module):
            return False
        return not any(
            _SHEET_MIME.search(_text(n) or "")
            or _SHEET_NAME.search(_text(n) or "")
            or self._names_media(n, module)
            for n in ast.walk(node)
        )

    def through_gate(self, node: ast.AST, module: Module) -> bool:
        return self._once(
            "gate",
            node,
            lambda: any(map(self.gate.search, self.called(node, module))),
        )

    def _names_media(self, node: ast.AST, module: Module) -> bool:
        name = _dotted(node)
        if not name:
            return False
        full = resolve(name, module.name, module.bound, self.reexports)
        return name in module.media or full in self.media

    def _sheet_media(self, call: ast.Call, module: Module) -> bool:
        return any(
            _SHEET_MIME.search(_text(n) or "") or self._names_media(n, module)
            for value in [*call.args, *(k.value for k in call.keywords)]
            for n in ast.walk(value)
        )

    def _made_by_gate(self, node: ast.AST, module: Module, held: set[str]) -> bool:
        """Whether an expression carries what the gate, or a way to it, gave."""
        for n in ast.walk(node):
            if isinstance(n, ast.Name) and n.id in held:
                return True
            if isinstance(n, ast.Call):
                full = self._full(n, module)
                if self.gate.search(full) or full in self.fed:
                    return True
        return False

    def handmade(self, whole: ast.AST, module: Module) -> list[ast.Call]:
        """The answers in ``whole`` whose body is not what the gate gave."""
        return self._once("handmade", whole, lambda: self._handmade(whole, module))

    def _handmade(self, whole: ast.AST, module: Module) -> list[ast.Call]:
        held: set[str] = set()
        for n in ast.walk(whole):
            if isinstance(n, ast.arg) and n.annotation is not None:
                written = _text(n.annotation) or _dotted(n.annotation)
                full = resolve(written, module.name, module.bound, self.reexports)
                if full.rsplit(".", 1)[-1] == "ExportResult" or full in self.fed:
                    held.add(n.arg)
        given: list[tuple[list[ast.expr], ast.AST]] = []
        for n in ast.walk(whole):
            if isinstance(n, ast.Assign):
                given.append((n.targets, n.value))
            elif isinstance(n, ast.AnnAssign | ast.NamedExpr) and n.value:
                given.append(([n.target], n.value))
            elif isinstance(n, ast.For | ast.comprehension):
                given.append(([n.target], n.iter))
            elif isinstance(n, ast.withitem) and n.optional_vars:
                given.append(([n.optional_vars], n.context_expr))
        while True:
            more = {
                x.id
                for targets, value in given
                if self._made_by_gate(value, module, held)
                for target in targets
                for x in ast.walk(target)
                if isinstance(x, ast.Name)
            } - held
            if not more:
                break
            held |= more
        found = []
        for n in ast.walk(whole):
            if isinstance(n, ast.Call) and (
                _last(n) in _ANSWERS or self._sheet_typed(n, module)
            ):
                body = n.args[:1] or [
                    k.value for k in n.keywords if k.arg in {"content", "path"}
                ]
                if not any(self._made_by_gate(b, module, held) for b in body):
                    found.append(n)
        return found

    def _gated_whole(self, whole: ast.AST, module: Module) -> bool:
        """It goes through the gate and answers nothing of its own making."""
        return self.through_gate(whole, module) and not self.handmade(whole, module)

    def _names_a_sheet_file(self, node: ast.AST) -> bool:
        return any(_SHEET_NAME.search(_text(n) or "") for n in ast.walk(node))

    def writes(self, what: str, nodes, whole: ast.AST, module: Module) -> bool:
        """Whether these nodes of ``whole`` (all of it, or its own, as ``what``
        says) make a spreadsheet or CSV file themselves."""
        return self._once(what, whole, lambda: self._writes(nodes(), whole, module))

    def _writes(self, nodes: list[ast.AST], whole: ast.AST, module: Module) -> bool:
        joined = False
        skip = _not_used(whole)
        for node in nodes:
            if id(node) not in skip and any(
                self._is_writer(value, module) for value in _held(node)
            ):
                return True
            if (text := _text(node)) is not None and self.xml.search(text):
                return True
            if isinstance(node, ast.Dict):
                for key, value in zip(node.keys, node.values, strict=True):
                    kind = (_text(key) or "").lower()
                    if kind == "content-type" and (
                        _SHEET_MIME.search(_text(value) or "")
                        or self._names_media(value, module)
                    ):
                        return True
                    if kind == "content-disposition" and (
                        self._names_a_sheet_file(value)
                        and not self._gated_whole(whole, module)
                    ):
                        return True
            if isinstance(node, ast.Assign | ast.AnnAssign) and node.value:
                if self._is_writer(node.value, module):
                    return True
                targets = (
                    node.targets if isinstance(node, ast.Assign) else [node.target]
                )
                if any(
                    isinstance(x, ast.Attribute) and x.attr == "media_type"
                    for x in targets
                ) and (
                    _SHEET_MIME.search(_text(node.value) or "")
                    or self._names_media(node.value, module)
                ):
                    if not self._gated_whole(whole, module):
                        return True
                if any(
                    isinstance(x, ast.Subscript)
                    and (_text(x.slice) or "").lower() == "content-disposition"
                    for x in targets
                ) and (
                    self._names_a_sheet_file(node.value)
                    and not self._gated_whole(whole, module)
                ):
                    return True
            if not isinstance(node, ast.Call):
                continue
            last = _last(node)
            if self.writers.search(self._full(node, module)):
                return True
            asked = {id(a) for a in _types(node)}
            if any(
                self._is_writer(a, module)
                for a in [*node.args, *(k.value for k in node.keywords)]
                if id(a) not in asked
            ):
                return True
            if (
                isinstance(node.func, ast.Attribute)
                and last.startswith("save")
                and isinstance(node.func.value, ast.Call)
                and self._full(node.func.value, module).startswith("pyexcel")
            ):
                return True
            if self._sheet_typed(node, module) and last not in _KEEPS:
                if not self.through_gate(whole, module) or any(
                    node is answer for answer in self.handmade(whole, module)
                ):
                    return True
            if last in _SHEET_METHODS:
                return True
            if last == "writestr" and node.args:
                if (_text(node.args[0]) or "").startswith("xl/"):
                    return True
            if (
                last == "join"
                and isinstance(node.func, ast.Attribute)
                and _text(node.func.value) in _SEPARATORS
            ):
                joined = True
            if last in _KEEPS and self._sheet_media(node, module):
                return True
            if last in _ANSWERS and (
                self._sheet_media(node, module) or self._names_a_sheet_file(node)
            ):
                # What the gate made may be answered with its media type.
                if not self.through_gate(whole, module) or any(
                    node is answer for answer in self.handmade(whole, module)
                ):
                    return True
        return joined and self._lines_of_a_file(whole)

    def _is_writer(self, node: ast.AST, module: Module) -> bool:
        """A writer named without being called, to be called later."""
        if not isinstance(node, ast.Name | ast.Attribute):
            return False
        full = resolve(_dotted(node), module.name, module.bound, self.reexports)
        return bool(self.writers.search(full))

    def _lines_of_a_file(self, whole: ast.AST) -> bool:
        """Joined cells are a file when lines are put together and it leaves as
        bytes, as a named spreadsheet or as an answer."""
        inner = list(ast.walk(whole))
        newline = any(map(_puts_lines_together, inner))
        leaves = any(
            isinstance(n, ast.Call) and _last(n) in _BUFFERS | _ANSWERS | _KEEPS
            for n in inner
        ) or any(
            re.search(r"\.(csv|tsv)\b", _text(n) or "")
            or _SHEET_MIME.search(_text(n) or "")
            for n in inner
        )
        return newline and leaves

    def _keeps_or_starts(self, node: ast.AST, module: Module) -> bool:
        for n in ast.walk(node):
            if isinstance(n, _Function) and any(
                _dotted(getattr(d, "func", d)).rsplit(".", 1)[-1]
                in {"task", "shared_task"}
                for d in n.decorator_list
            ):
                return True
            if not isinstance(n, ast.Call):
                continue
            last = _last(n)
            if last in _KEEPS | _STARTS or _UPLOADS.search(last):
                return True
            # A function (not a type being built) told what the file is.
            if last[:1].islower() and any(k.arg in _FILE_WORDS for k in n.keywords):
                return True
        return False

    def follow(self, modules: list[Module]) -> None:
        """Which app definitions keep or write a file, through one another."""
        found = [
            (f"{m.name}.{node.name}", node, m)
            for m in modules
            for node in m.tree.body
            if isinstance(node, _Definition)
        ]
        self.media = {f"{m.name}.{name}" for m in modules for name in m.media}
        self.fed = {n for n, node, m in found if self.through_gate(node, m)}
        while more := {
            name
            for name, node, module in found
            if name not in self.fed and self._uses(node, module, self.fed)
        }:
            self.fed |= more
        for name, node, module in found:
            if self.writes(
                "all", lambda node=node: list(ast.walk(node)), node, module
            ) or (self._keeps_or_starts(node, module)):
                self.hot.add(name)
        while True:
            more = {
                name
                for name, node, module in found
                if name not in self.hot and self._calls_hot(node, module)
            }
            if not more:
                return
            self.hot |= more

    def _uses(self, node: ast.AST, module: Module, names: set[str]) -> bool:
        """Whether a definition calls one of these, or is handed one by type."""
        return any(
            ".".join(parts[:end]) in names
            for parts in self._once("uses", node, lambda: self._used(node, module))
            for end in range(2, len(parts) + 1)
        )

    def _used(self, node: ast.AST, module: Module) -> list[list[str]]:
        used = set(self.called(node, module))
        for n in ast.walk(node):
            if isinstance(n, ast.arg) and n.annotation is not None:
                written = _text(n.annotation) or _dotted(n.annotation)
                used.add(resolve(written, module.name, module.bound, self.reexports))
        return [name.split(".") for name in used]

    def _calls_hot(self, node: ast.AST, module: Module) -> bool:
        return self._uses(node, module, self.hot)

    def proven(self, node: ast.AST | None, module: Module) -> bool:
        """Whether a definition matched by its name alone is shown to be none of
        the mechanism: it makes no bytes, starts no task, keeps no file, answers
        with no file but the gate's, and calls nothing in the app that does."""
        if not isinstance(node, _Definition):
            return False
        return self._once("proven", node, lambda: self._proven(node, module))

    def _proven(self, node: ast.AST, module: Module) -> bool:
        if self.writes("all", lambda node=node: list(ast.walk(node)), node, module):
            return False
        if self._keeps_or_starts(node, module) or self._calls_hot(node, module):
            return False
        gated = self.through_gate(node, module)
        if self.handmade(node, module):
            return False
        if any(_HANDED.search(_text(n) or "") for n in ast.walk(node)) and not (
            gated or self._uses(node, module, self.fed)
        ):
            return False
        for n in ast.walk(node):
            if isinstance(n, ast.Constant) and isinstance(n.value, bytes):
                return False
            if isinstance(n, ast.Call):
                last = _last(n)
                if last in _BUFFERS:
                    return False
        return True


def _calls(modules: Iterable[Module], reexports: dict[str, str]) -> Iterator[str]:
    for module in modules:
        # A function of the module's own hides an import of the same name.
        own = {n.name for n in ast.walk(module.tree) if isinstance(n, _Function)}
        for n in _live(module.tree):
            if isinstance(n, ast.Call):
                name = _dotted(n.func)
                if name.partition(".")[0] in own and name.partition(".")[0] in (
                    module.bound
                ):
                    continue
                yield resolve(name, module.name, module.bound, reexports)


def used(modules: list[Module], signature: dict, reexports: dict[str, str]) -> bool:
    """A real call of the gate; where the app also exports in the background, a
    call of the shared road too."""
    gate = re.compile(signature["gate"])
    road = re.compile(signature["road"])
    job = re.compile(signature["background"])
    called = set(_calls(modules, reexports))
    if not any(gate.search(c) or road.search(c) for c in called):
        return False
    background = False
    for module in modules:
        for n in ast.walk(module.tree):
            if isinstance(n, _Function) and any(
                _dotted(getattr(d, "func", d)).rsplit(".", 1)[-1]
                in {"task", "shared_task"}
                for d in n.decorator_list
            ):
                background |= bool(job.search(f"{module.name}.{n.name}"))
            if isinstance(n, ast.Call) and _last(n) in _STARTS:
                named = [_dotted(n.func), *(_dotted(a) for a in n.args)]
                background |= any(job.search(name) for name in named)
    return not background or any(road.search(c) for c in called)


def own_columns(
    modules: list[Module], signature: dict, reexports: dict[str, str]
) -> dict[str, list[int]]:
    """Path to the lines where app code gives the gate columns or headings.

    A column is built by the kernel's column types, or by an app function that
    hands its own argument to one (then the place is who calls it).
    """
    column = re.compile(signature["columns"])
    functions = [
        (f"{m.name}.{node.name}", node, m)
        for m in modules
        for node in m.tree.body
        if isinstance(node, _Function)
    ]

    def builds(call: ast.Call, module: Module, wrappers: set[str]) -> bool:
        full = resolve(_dotted(call.func), module.name, module.bound, reexports)
        return bool(column.search(full)) or full in wrappers

    def passes_on(node: ast.AST, module: Module, wrappers: set[str]) -> set[int]:
        """The building calls in a function that only hand its arguments on."""
        given = {a.arg for a in ast.walk(node.args) if isinstance(a, ast.arg)}
        # Loop variables over an argument are the argument still.
        for n in ast.walk(node):
            if isinstance(n, ast.comprehension | ast.For):
                if {x.id for x in ast.walk(n.iter) if isinstance(x, ast.Name)} & given:
                    given |= {
                        x.id for x in ast.walk(n.target) if isinstance(x, ast.Name)
                    }
        return {
            id(c)
            for c in ast.walk(node)
            if isinstance(c, ast.Call)
            and builds(c, module, wrappers)
            and given
            & {
                x.id
                for a in [*c.args, *(k.value for k in c.keywords)]
                for x in ast.walk(a)
                if isinstance(x, ast.Name)
            }
        }

    wrappers: set[str] = set()
    while True:
        more = {
            name
            for name, node, module in functions
            if name not in wrappers and passes_on(node, module, wrappers)
        }
        if not more:
            break
        wrappers |= more
    handed_on = {
        call
        for name, node, module in functions
        for call in passes_on(node, module, wrappers)
    }
    found: dict[str, list[int]] = {}
    for module in modules:
        lines = sorted(
            n.lineno
            for n in ast.walk(module.tree)
            if isinstance(n, ast.Call)
            and id(n) not in handed_on
            and builds(n, module, wrappers)
        )
        if lines:
            found[module.path] = lines
    return found
