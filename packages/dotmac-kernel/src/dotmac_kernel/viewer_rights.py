"""Rights a page's own code asks through the viewer and nobody looks up.

A page's context holds only the rights that were looked up for its list
(``permission_codes``, ``api_context``), so ``ctx.can`` of any other right is
"no" for everybody, a super administrator too. This reads each resource's
code, and that of every declared list no resource covers, without running it,
and names such a right. A function handed only the viewer's ``can`` is followed
too; where the right there comes from data, its module says in ``asks_of_can``
what it may ask. What it can't read it names as well. The kernel's and the staff
workspace's own questions come from the declarations and are looked up from
them; their code is not read.
"""

from __future__ import annotations

import ast
import builtins
import dataclasses
import importlib.util
import inspect
import re
import sys
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import suppress
from contextvars import ContextVar
from functools import cache, partial
from types import FunctionType, MethodType, ModuleType
from typing import Any

from dotmac_kernel.permissions import active_permissions

__all__ = [
    "findings",
    "looked_up",
    "page_codes",
    "rights_where_installed",
    "unnamed_rights",
]

_OURS = ("dotmac_", "app.", "example_control.")
_GENERIC = ("dotmac_kernel", "dotmac_staff_workspace", "dotmac_ui")
_VIEWERS = frozenset({"ctx", "context", "viewer"})
_ANNOTATED = ("ListContext", "ActionContext", "Viewer")
_UNKNOWN = object()
#: What a parameter holds that was handed the viewer's ``can``.
_CAN = object()
#: Kernel calls ``(ctx, data code, ...)`` that read records under their own rule.
_READERS = frozenset(
    {"record_choices", "record_title", "seen_records", "dataset_for", "read_data"}
)
#: Marks, among the rights a function asks, a data object it reads.
_DATA = "data:"
#: A right read off what a module was given.
_OF_ENTRY = re.compile(r"\.(?:can|holds)\(\w+\.(\w+)\)$")
#: Set by the check tool only: may a module be imported to be read?
_LOADING: ContextVar[bool] = ContextVar("viewer_rights_loading", default=False)


def _ours(module: str | None) -> bool:
    return bool(module) and str(module).startswith(_OURS)


def _read(module: str | None) -> bool:
    """A module's own code: what is read."""
    return _ours(module) and str(module).split(".")[0] not in _GENERIC


def rights_where_installed(*codes: str) -> Callable[[], tuple[str, ...]]:
    """``asks_rights=`` for rights whose module may be absent: asking the
    platform about a right nobody declares is refused. A right spelt wrong is
    left out too, and ``findings`` then says it is never looked up."""

    def asked() -> tuple[str, ...]:
        known = set(active_permissions().codes())
        return tuple(code for code in codes if code in known)

    return asked


# ── what is looked up ───────────────────────────────────────────────────────


def _spec_codes(spec: Any) -> set[str]:
    """What the context of every road over a list answers, from its spec."""
    from dotmac_kernel.lists import rights_of

    codes = {spec.read}
    for action in spec.actions:
        codes.update(rights_of(action.permission))
    if spec.version is not None:
        codes.update(spec.version.rights)
    # A list declared from data says which rights the data asks about.
    codes.update(getattr(spec.reader, "permissions", ()))
    return codes


def page_codes(spec: Any, catalogue: Any = None) -> frozenset[str]:
    """Every right a list's page looks up. The workspace builds its contexts
    with it (``list_runtime.permission_codes``) and the check below judges by
    it: one list of them, so the two can't drift apart."""
    from dotmac_kernel.doctype_resource import all_resources, resource_of

    codes = _spec_codes(spec)
    # The general lists (files, messages) ask a private record's own rule about
    # their rows, so the rights that rule asks are answered on every list.
    for private in all_resources():
        if not private.model.__kind__.never_out:
            continue
        if private.asks_rights is not None:
            codes.update(private.asks_rights())
        # who sees every row of it, also what its own list keeps back
        if private.data.sees_all:
            codes.add(private.data.sees_all)
    item = resource_of(spec.code)
    if item is not None and item.asks_rights is not None:
        codes.update(item.asks_rights())
    if catalogue is not None:
        codes.update(c.permission for c in catalogue.columns if c.permission)
    codes.update(f.permission for f in spec.filters if f.permission)
    if spec.export_permission:
        codes.add(spec.export_permission)
    return frozenset(codes)


def looked_up(item: Any) -> frozenset[str]:
    """The rights every road of this record looks up: its list, its page, a
    press and the API. A right only one of them has is not counted."""
    codes = _spec_codes(item.kind.declared.spec)
    codes.update(c.permission for c in item.data.columns if c.permission)
    if item.asks_rights is not None:
        codes.update(item.asks_rights())
    return frozenset(codes)


# ── the code a resource holds ───────────────────────────────────────────────


def _roots(item: Any) -> list[Any]:
    from dotmac_kernel import record_actions

    model = item.model
    kind = model.__kind__
    found = [item, item.kind.declared.spec, item.data, kind]
    found += [c for (of, _), c in record_actions._WIRED.items() if of == kind.code]
    found.append(record_actions._CHECKS.get(model))
    for held in (record_actions._MAKES, record_actions._OWN):
        found += [said for (of, _), said in held.items() if of is model]
    return found


def _attributes(value: Any) -> Iterator[Any]:
    if dataclasses.is_dataclass(value):
        for one in dataclasses.fields(value):
            yield getattr(value, one.name, None)
    yield from getattr(value, "__dict__", {}).values()
    for cls in type(value).__mro__:
        slots = cls.__dict__.get("__slots__", ())
        for name in (slots,) if isinstance(slots, str) else slots:
            yield getattr(value, name, None)


def _functions(item: Any, roots: list[Any]) -> Iterator[FunctionType]:
    """Every function these declarations of ``item`` hold, through closures.
    The record's page is walked on its own: it looks up more."""
    from dotmac_kernel.doctype_resource import Resource
    from dotmac_kernel.modules import ModuleManifest
    from dotmac_kernel.records import RecordSpec

    seen: set[int] = set()
    kept: list[Any] = []  # alive while ids are remembered
    waiting = list(roots)
    while waiting:
        value = waiting.pop()
        if value is None or isinstance(value, str | bytes | type | ModuleType):
            continue
        if id(value) in seen:
            continue
        seen.add(id(value))
        kept.append(value)
        if isinstance(value, Resource) and value is not item:
            continue  # its own code is read under its own name
        if isinstance(value, RecordSpec) and not any(value is r for r in roots):
            continue
        if isinstance(value, ModuleManifest):
            continue  # a command names its module: not this record's code
        if isinstance(value, FunctionType):
            if _read(value.__module__):
                yield value
            for cell in value.__closure__ or ():
                try:
                    waiting.append(cell.cell_contents)
                except ValueError:
                    continue
            waiting.extend(value.__defaults__ or ())
        elif isinstance(value, MethodType):
            waiting += [value.__func__, value.__self__]
        elif isinstance(value, partial):
            waiting += [value.func, *value.args, *value.keywords.values()]
        elif isinstance(value, Mapping):
            waiting.extend(value.values())
        elif isinstance(value, list | tuple | set | frozenset):
            waiting.extend(value)
        elif _ours(type(value).__module__):
            waiting.extend(_attributes(value))
            if _read(type(value).__module__):
                waiting.extend(
                    v for v in vars(type(value)).values() if inspect.isfunction(v)
                )


# ── reading one function ────────────────────────────────────────────────────


@cache
def _nodes(module: str) -> Mapping[tuple[str, int], list[Any]]:
    """The functions of a module's source, by name and first line."""
    found: dict[tuple[str, int], list[Any]] = {}
    try:
        tree = ast.parse(inspect.getsource(sys.modules[module]))
    except (OSError, TypeError, KeyError, SyntaxError):
        return found
    for node in ast.walk(tree):
        if isinstance(node, ast.Lambda):
            found.setdefault(("<lambda>", node.lineno), []).append(node)
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            lines = [d.lineno for d in node.decorator_list] + [node.lineno]
            found.setdefault((node.name, min(lines)), []).append(node)
    return found


def _loaded(name: str) -> None:
    with suppress(ImportError):  # not installed: its names stay unknown
        importlib.import_module(name)


def _member(owner: Any, name: str) -> Any:
    """An attribute, without running anything that might load a module."""
    if isinstance(owner, ModuleType):
        found = owner.__dict__.get(name, _UNKNOWN)
        if found is _UNKNOWN:  # a module's own module, if it is loaded
            return sys.modules.get(f"{owner.__name__}.{name}", _UNKNOWN)
        return found
    if isinstance(owner, type):
        return inspect.getattr_static(owner, name, _UNKNOWN)
    return getattr(owner, name, _UNKNOWN)


class _Names:
    """What a name in a function's body stands for, where that can be told
    without running it."""

    def __init__(
        self, fn: FunctionType, body: list[Any], bound: Mapping[str, Any]
    ) -> None:
        self.local: dict[str, Any] = dict(bound)
        #: parameters handed the viewer's ``can``, also where given again
        self.askers = {name for name, value in bound.items() if value is _CAN}
        self.globals = fn.__globals__
        for name, cell in zip(
            fn.__code__.co_freevars, fn.__closure__ or (), strict=False
        ):
            try:
                self.local.setdefault(name, cell.cell_contents)
            except ValueError:
                continue
        package = fn.__globals__.get("__package__")
        assigned: dict[str, list[Any]] = {}
        for node in body:
            if isinstance(node, ast.ImportFrom | ast.Import):
                self._imported(node, package)
            elif isinstance(node, ast.Assign) and len(node.targets) == 1:
                if isinstance(target := node.targets[0], ast.Name):
                    assigned.setdefault(target.id, []).append(node.value)
        for name, values in assigned.items():
            said = [self.value(v) for v in values]
            self.local[name] = said[0] if len(said) == 1 else _UNKNOWN

    def _imported(self, node: Any, package: str | None) -> None:
        """What a local ``import`` names. At a start only modules already
        loaded are looked at: importing registers a module's checks, settings
        and events, also of one this application doesn't compose. The check
        tool, which runs nothing afterwards, may load them (``load=True``)."""
        if isinstance(node, ast.Import):
            for one in node.names:
                name = one.name if one.asname else one.name.split(".")[0]
                if _LOADING.get():
                    _loaded(one.name)
                if found := sys.modules.get(name):
                    self.local[one.asname or name] = found
            return
        source = "." * node.level + (node.module or "")
        try:
            full = importlib.util.resolve_name(source, package)
        except ImportError:  # a relative name that goes nowhere
            return
        if _LOADING.get():
            for name in ("", *(f".{one.name}" for one in node.names)):
                _loaded(full + name)
        module = sys.modules.get(full)
        for one in node.names:
            found = _UNKNOWN if module is None else _member(module, one.name)
            if found is not _UNKNOWN:
                self.local[one.asname or one.name] = found

    def value(self, node: Any) -> Any:
        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, ast.Name):
            if node.id in self.local:
                return self.local[node.id]
            if node.id in self.globals:
                return self.globals[node.id]
            return getattr(builtins, node.id, _UNKNOWN)
        if isinstance(node, ast.Attribute):
            owner = self.value(node.value)
            if owner is _UNKNOWN:
                return _UNKNOWN
            return _member(owner, node.attr)
        if isinstance(node, ast.Subscript):
            owner, key = self.value(node.value), self.value(node.slice)
            if isinstance(owner, Mapping | tuple | list):
                try:
                    return owner[key]
                except (KeyError, IndexError, TypeError):
                    return _UNKNOWN
            return _UNKNOWN
        if isinstance(node, ast.Tuple | ast.List):
            said = tuple(self.value(v) for v in node.elts)
            return _UNKNOWN if _UNKNOWN in said else said
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "get"
            and not node.keywords
        ):
            # a registry of functions, looked in with names that are known
            owner = self.value(node.func.value)
            said = [self.value(a) for a in node.args]
            if isinstance(owner, Mapping) and said and _UNKNOWN not in said:
                try:
                    return owner.get(*said)
                except TypeError:
                    return _UNKNOWN
            return _UNKNOWN
        if isinstance(node, ast.JoinedStr):
            parts = [
                self.value(v.value if isinstance(v, ast.FormattedValue) else v)
                for v in node.values
            ]
            return (
                "".join(parts) if all(isinstance(p, str) for p in parts) else _UNKNOWN
            )
        return _UNKNOWN


def _codes(value: Any) -> tuple[str, ...] | None:
    if isinstance(value, str):
        return (value,) if value else ()
    if isinstance(value, tuple | list | set | frozenset) and all(
        isinstance(v, str) for v in value
    ):
        return tuple(v for v in value if v)
    return None


def _parameters(node: Any) -> list[ast.arg]:
    said = node.args
    return [*said.posonlyargs, *said.args, *said.kwonlyargs]


def _viewer_names(node: Any) -> set[str]:
    """The parameters, here and in functions inside, that carry the viewer."""
    found = set()
    for one in ast.walk(node):
        if not isinstance(one, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda):
            continue
        for arg in _parameters(one):
            said = ast.unparse(arg.annotation) if arg.annotation else ""
            if (
                arg.arg in _VIEWERS
                or any(word in said for word in _ANNOTATED)
                or (isinstance(one, ast.Lambda) and arg.arg == "c")
            ):
                found.add(arg.arg)
    return found


def _is_viewer(node: Any, viewers: set[str]) -> bool:
    if isinstance(node, ast.Name):
        return node.id in viewers
    return isinstance(node, ast.Attribute) and node.attr in ("ctx", "viewer")


def _lookups(
    fn: FunctionType, bound: Mapping[str, Any], seen: set[Any]
) -> Iterator[tuple[tuple[str, ...], str, str]]:
    """``(rights, where, "")`` for each question this function and those it
    hands the viewer to ask; ``((), where, what)`` for one that can't be read."""
    key = (fn.__code__, tuple(sorted((k, repr(v)) for k, v in bound.items())))
    if key in seen:
        return
    seen.add(key)
    where = f"{fn.__module__}.{fn.__qualname__}"
    code = fn.__code__
    nodes = _nodes(fn.__module__).get((code.co_name, code.co_firstlineno), [])
    if not nodes:
        if {"can", "holds"} & set(code.co_names):
            yield (), where, "its source can't be read"
        return
    for node in nodes:
        body = list(ast.walk(node))
        names = _Names(fn, body, bound)
        viewers = _viewer_names(node) | (_VIEWERS & set(code.co_freevars))
        yield from _questions(body, names, viewers, where, seen)


def _questions(
    body: list[Any], names: _Names, viewers: set[str], where: str, seen: set[Any]
) -> Iterator[tuple[tuple[str, ...], str, str]]:
    called = {id(n.func) for n in body if isinstance(n, ast.Call)}
    #: names that hold the viewer's ``can``: handed in, or taken from it here
    askers = names.askers | {
        node.targets[0].id
        for node in body
        if isinstance(node, ast.Assign)
        and len(node.targets) == 1
        and isinstance(node.targets[0], ast.Name)
        and _is_question(node.value, viewers, set())
    }
    for node in body:
        if isinstance(node, ast.Compare) and any(
            isinstance(c, ast.Attribute)
            and c.attr == "permissions"
            and _is_viewer(c.value, viewers)
            for c in node.comparators
        ):
            rights = _codes(names.value(node.left))
            yield (rights or (), where, "" if rights else ast.unparse(node))
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        asked_by_name = isinstance(func, ast.Name) and func.id in askers
        if (
            asked_by_name
            or (isinstance(func, ast.Attribute) and func.attr in ("can", "holds"))
        ) and (len(node.args) == 1 and not node.keywords):
            rights = _codes(names.value(node.args[0]))
            if rights is not None:
                yield rights, where, ""
                continue
            if asked_by_name or _is_viewer(func.value, viewers):
                # a right from data: the module may name what it can be
                said = names.globals.get("asks_of_can")
                if callable(said):
                    yield tuple(sorted(said())), where, ""
                else:
                    yield (), where, ast.unparse(node)
                continue
        if (read := _data_read(node, names)) is not None:
            code = read[0]
            yield ((_DATA + code,) if code else ()), where, read[1]
            continue
        yield from _handed(node, names, viewers, askers, where, seen, called)


def _data_read(node: ast.Call, names: _Names) -> tuple[str, str] | None:
    """``(data code, "")`` where this call reads another data object's records
    for the viewer, ``("", what)`` where which one can't be told; else None."""
    from dotmac_kernel.list_of import _RecordChoices

    target = names.value(node.func)
    if isinstance(target, type) and issubclass(target, _RecordChoices):
        at = 0
    elif getattr(target, "__name__", "") in _READERS and str(
        getattr(target, "__module__", "")
    ).startswith("dotmac_kernel"):
        at = 1
    else:
        return None
    code = names.value(node.args[at]) if len(node.args) > at else _UNKNOWN
    if isinstance(code, str) and code:
        return code, ""
    return "", f"reads data named at run time: {ast.unparse(node)}"


def _is_question(node: Any, viewers: set[str], askers: set[str]) -> bool:
    """``viewer.can`` itself, or a name that holds it, also as ``can or other``."""
    if isinstance(node, ast.BoolOp):
        return any(_is_question(one, viewers, askers) for one in node.values)
    if isinstance(node, ast.Name):
        return node.id in askers
    return (
        isinstance(node, ast.Attribute)
        and node.attr in ("can", "holds")
        and _is_viewer(node.value, viewers)
    )


def _handed(
    node: ast.Call,
    names: _Names,
    viewers: set[str],
    askers: set[str],
    where: str,
    seen: set[Any],
    called: set[int],
) -> Iterator[tuple[tuple[str, ...], str, str]]:
    """A call that is handed the viewer, or its ``can``."""
    given = [*node.args, *(k.value for k in node.keywords)]
    whole = any(_is_viewer(a, viewers) for a in given)
    asker = any(_is_question(a, viewers, askers) and id(a) not in called for a in given)
    if not (whole or asker):
        return
    text = ast.unparse(node.func)
    target = names.value(node.func)
    skip = 0
    if isinstance(target, MethodType):
        target, skip = target.__func__, 1
    # a module's own function; one of the generic code only for the ``can``
    if isinstance(target, FunctionType) and (
        _read(target.__module__) or (asker and not whole and _ours(target.__module__))
    ):
        parameters = list(inspect.signature(target).parameters)[skip:]
        said = dict(zip(parameters, node.args, strict=False))
        said.update({k.arg: k.value for k in node.keywords if k.arg})
        bound = {}
        for name, expression in said.items():
            if _is_question(expression, viewers, askers):
                bound[name] = _CAN
            elif (value := names.value(expression)) is not _UNKNOWN and _codes(
                value
            ) is not None:
                bound[name] = value
        yield from _lookups(target, bound, seen)
        return
    if asker:
        yield (), where, f"the viewer's question is handed to {text}(...)"
    if not whole:
        return
    if target is _UNKNOWN or target is None:
        yield (), where, f"the viewer is handed to {text}(...)"
    elif _ours(getattr(target, "__module__", None)):
        if isinstance(target, type):
            return  # a value that carries the viewer: who reads it is read
        if not isinstance(target, FunctionType):
            yield (), where, f"the viewer is handed to {text}(...)"
        else:  # generic code given a right by name
            yield from _named(node, names, where)


def _named(
    node: ast.Call, names: _Names, where: str
) -> Iterator[tuple[tuple[str, ...], str, str]]:
    known = set(active_permissions().codes())
    for one in [*node.args, *(k.value for k in node.keywords)]:
        value = names.value(one)
        if isinstance(value, str) and value in known:
            yield (value,), where, ""


# ── what the start and the check tool say ───────────────────────────────────


def _data_rule(code: str, box_of: str = "") -> tuple[set[str], set[str]] | None:
    """What reading the records of the data ``code`` asks: the right to name
    them, ``sees_all``, and what its own rule asks; with what of the rule can't
    be read. None: the data isn't composed.

    ``box_of``: read by a box of that module's record. Where the data says what
    another module's box may choose (``elsewhere``), its ``barred`` is asked
    with no right held there, so none of it has to be looked up."""
    from dotmac_kernel.contributions import installed_datasets

    data = next((one for one in installed_datasets() if one.code == code), None)
    if data is None:
        return None
    named = (c.permission for c in data.columns if c.name in data.named_by)
    wanted = {data.permission, data.sees_all, *named}
    unread: set[str] = set()
    seen: set[Any] = set()
    rule = [getattr(data.reader, "own", None), getattr(data.reader, "barred", None)]
    if (
        box_of
        and getattr(data.reader, "elsewhere", None) is not None
        and box_of != code.partition(".")[0]
    ):
        del rule[1]
    for fn in _functions(None, rule):
        for rights, where, unreadable in _lookups(fn, {}, seen):
            wanted.update(rights)
            if unreadable:
                unread.add(f"{where}: {unreadable}")
    return {right for right in wanted if right}, unread


def _box_reads(spec: Any) -> Iterator[tuple[str, str, str]]:
    """``(data code, box, "")`` for every box of this list's staff forms whose
    choices are read from another data object."""
    from dotmac_kernel.list_of import _RecordChoices

    for action in spec.actions:
        for box in getattr(action, "fields", ()):
            if isinstance(box.options, _RecordChoices):
                yield box.options.code, f"box {action.code}.{box.name}", ""


def _points_named(functions: Iterable[FunctionType]) -> set[str]:
    """The extension points these functions, and what they call, read."""
    from dotmac_kernel.contributions import ExtensionPoint, installed_points

    points = installed_points()
    found: set[str] = set()
    seen: set[Any] = set()
    waiting = list(functions)
    while waiting:
        fn = waiting.pop()
        code = fn.__code__
        if code in seen:
            continue
        seen.add(code)
        for node in _nodes(fn.__module__).get((code.co_name, code.co_firstlineno), []):
            body = list(ast.walk(node))
            names = _Names(fn, body, {})
            for one in body:
                if isinstance(one, ast.Name | ast.Attribute | ast.Constant):
                    value = names.value(one)
                    if isinstance(value, ExtensionPoint):
                        value = value.name
                    if isinstance(value, str) and value in points:
                        found.add(value)
                if isinstance(one, ast.Call):
                    target = names.value(one.func)
                    if isinstance(target, MethodType):
                        target = target.__func__
                    if isinstance(target, FunctionType) and _read(target.__module__):
                        waiting.append(target)
    return found


def _given(
    points: Iterable[str], seen: set[Any]
) -> Iterator[tuple[tuple[str, ...], str, str]]:
    """What the code other modules give to ``points`` asks the viewer."""
    from dotmac_kernel.contributions import installed_points

    for point in sorted(points):
        for fn in _functions(None, list(installed_points().get(point, ()))):
            for rights, where, unreadable in _lookups(fn, {}, seen):
                yield rights, f"{where}, given to {point}", unreadable


def _said_right(entry: Any, name: str) -> str:
    """``entry.right``, or that of what a `Partner` gives."""
    value = getattr(entry, name, None) or getattr(
        getattr(entry, "target", None), name, None
    )
    return value if isinstance(value, str) else ""


def _entry_rights(unreadable: str, points: Iterable[str]) -> tuple[str, ...]:
    """``ctx.can(entry.right)``: that attribute of everything given to the
    points this record reads."""
    from dotmac_kernel.contributions import installed_points

    if not (said := _OF_ENTRY.search(unreadable)):
        return ()
    values = (
        _said_right(entry, said[1])
        for point in points
        for entry in installed_points().get(point, ())
    )
    return tuple(sorted({v for v in values if v}))


def _row_rights(item: Any) -> tuple[str, ...]:
    """A right kept on the row: the rights of what the point that fills it is
    given (``row_right_from``), else of any point of its own module."""
    from dotmac_kernel.contributions import installed_points

    kind = item.model.__kind__
    if not kind.row_right:
        return ()
    own = f"{item.code.split('.')[0]}."
    values = (
        _said_right(entry, "right")
        for point, entries in installed_points().items()
        if (
            point == kind.row_right_from
            if kind.row_right_from
            else point.startswith(own)
        )
        for entry in entries
    )
    return tuple(sorted({v for v in values if v}))


def _row_point_unread(item: Any) -> str:
    """The point a kind names for its row's right that no module declares."""
    from dotmac_kernel.contributions import installed_manifests

    named = item.model.__kind__.row_right_from
    declared = (
        point.name
        for manifest in installed_manifests()
        for point in manifest.extension_points
    )
    if not named or named in declared:
        return ""
    return f"no module declares the point {named}"


def _buttons(item: Any) -> list[Any]:
    """The ``when`` of each button other modules put on this record's page: it
    is handed the page's context."""
    from dotmac_kernel.contributions import installed_manifests

    kind = item.model.__kind__.code
    return [
        button.when
        for manifest in installed_manifests()
        for button in getattr(manifest, "record_buttons", ())
        if button.of in (kind, "*") and button.when is not None
    ]


def _declared(item: Any) -> Iterator[tuple[tuple[str, ...], str, str]]:
    """Questions the generic code asks from a declaration and looks up nowhere
    by itself: the rights of the commands an action asks."""
    from dotmac_kernel import record_actions
    from dotmac_kernel.lists import rights_of

    kind = item.model.__kind__
    for action in kind.record_actions:
        command = record_actions._WIRED.get((kind.code, action.code))
        for asked, _ in getattr(command, "runs", ()):
            other = record_actions._WIRED.get(
                (asked.split(".")[1], asked.split(".")[2])
            )
            right = getattr(getattr(other, "action", None), "right", None)
            if right:
                yield rights_of(right), f"{kind.code}.{action.code} runs {asked}", ""


def _expanded(
    owner: str,
    rights: tuple[str, ...],
    where: str,
    unread: set[str],
    rules: dict[str, Any],
) -> Iterator[tuple[str, str]]:
    """Each right asked as ``(right, "")``, and each data object read as the
    rights its rule asks, as ``(right, data code)``."""
    for right in rights:
        if not right.startswith(_DATA):
            yield right, ""
            continue
        code = right.removeprefix(_DATA)
        box_of = owner.partition(".")[0] if where.startswith("box ") else ""
        held_as = f"{code}|{box_of}"
        if held_as not in rules:
            rules[held_as] = _data_rule(code, box_of)
        if rules[held_as] is None:
            continue
        wanted, unreadable = rules[held_as]
        unread.update(f"{owner}: the rule of data {code}: {u}" for u in unreadable)
        for one in sorted(wanted):
            yield one, code


@dataclasses.dataclass
class _Found:
    known: set[str]
    unnamed: dict[tuple[str, str], str] = dataclasses.field(default_factory=dict)
    unread: set[str] = dataclasses.field(default_factory=set)
    nowhere: set[str] = dataclasses.field(default_factory=set)


def _names_nothing(code: str) -> bool:
    """Whether a box's record is neither a known kind nor data a running
    module could have: its box is never offered. A module that is off has
    nothing to say."""
    from dotmac_kernel.contributions import installed_datasets, installed_manifests
    from dotmac_kernel.doctype import kind_named

    if any(data.code == code for data in installed_datasets()):
        return False
    module, dot, _ = code.partition(".")
    if not dot:
        return kind_named(code) is None
    return any(m.code == module for m in installed_manifests())


def _boxes_of_nothing(owner: str, spec: Any, found: _Found) -> None:
    for code, where, _ in _box_reads(spec):
        if _names_nothing(code):
            found.nowhere.add(
                f"{owner}: {where} names {code}, which is no data: never offered"
            )


def _judge(
    code: str,
    asked: list[tuple[tuple[str, ...], str, str]],
    points: set[str],
    held: frozenset[str],
    for_data: frozenset[str],
    rules: dict[str, Any],
    found: _Found,
) -> None:
    """One record's or list's questions against what its page looks up. What a
    data object's rule asks is against ``for_data``: a page also looks up what
    reads each kind of record."""
    for rights, where, unreadable in sorted(asked, key=lambda a: a[1:]):
        if unreadable and (kept := _entry_rights(unreadable, points)):
            rights, unreadable = kept, ""
        if unreadable:
            found.unread.add(f"{code}: {where}: {unreadable}")
        for right, data in _expanded(code, rights, where, found.unread, rules):
            if data:
                if right not in for_data and right in found.known:
                    said = f"the rule of data {data}, read in {where}"
                    found.unnamed.setdefault((code, right), said)
            elif right in held:
                continue
            elif right in found.known:
                found.unnamed.setdefault((code, right), where)
            else:
                found.unread.add(
                    f"{code}: {where}: {right}, which no installed module declares"
                )


def _other_lists(every: Iterable[Any]) -> Iterator[tuple[Any, Any]]:
    """``(list, its column catalogue)`` for every installed list and record kind
    that no resource covers."""
    from dotmac_kernel.contributions import installed_manifests

    manifests = installed_manifests()
    catalogues = {
        one.code: one for m in manifests for one in getattr(m, "column_catalogues", ())
    }
    taken = {item.kind.declared.spec.code for item in every}
    for manifest in manifests:
        for spec in getattr(manifest, "lists", ()):
            if spec.code not in taken:
                taken.add(spec.code)
                yield spec, catalogues.get(spec.columns)


def findings(
    items: Iterable[Any] | None = None, *, load: bool = False
) -> tuple[list[str], list[str]]:
    """``(never looked up, can't be read)``, each said with the resource, the
    right or the question, and where it is asked."""
    token = _LOADING.set(load)
    try:
        return _findings(items)
    finally:
        _LOADING.reset(token)


def _findings(items: Iterable[Any] | None) -> tuple[list[str], list[str]]:
    from dotmac_kernel import record_actions
    from dotmac_kernel.doctype_resource import loaded_resources

    found = _Found(set(active_permissions().codes()))
    every = loaded_resources()
    rules: dict[str, Any] = {}
    # a record's page also looks up what reads each kind of record
    reads = frozenset(one.kind.declared.spec.read for one in every)
    for item in every if items is None else items:
        have = looked_up(item)
        on_page = have | reads
        sections = getattr(item.record, "sections", ())  # a line has no page
        on_page |= {s.read for s in sections if getattr(s, "read", None)}
        # a form and a list page also look up what reads each kind of record
        boxes = [
            ((_DATA + code,), where, said)
            for code, where, said in _box_reads(item.kind.declared.spec)
        ]
        rows = [
            (_row_rights(item), "a right kept on its rows", _row_point_unread(item))
        ]
        for roots, held, first in (
            (_roots(item), have, [*_declared(item), *boxes, *rows]),
            ([item.record, *_buttons(item)], on_page, []),
        ):
            seen: set[Any] = set()
            asked = list(first)
            functions = list(_functions(item, roots))
            for fn in functions:
                asked.extend(_lookups(fn, {}, seen))
            points = _points_named(functions)
            asked.extend(_given(points, seen))
            _judge(item.code, asked, points, held, have | reads, rules, found)
        _boxes_of_nothing(item.code, item.kind.declared.spec, found)
    if items is None:
        for spec, catalogue in _other_lists(every):
            held = page_codes(spec, catalogue)
            seen = set()
            asked = [
                ((_DATA + code,), where, said) for code, where, said in _box_reads(spec)
            ]
            functions = list(_functions(None, [spec]))
            for fn in functions:
                asked.extend(_lookups(fn, {}, seen))
            points = _points_named(functions)
            asked.extend(_given(points, seen))
            _judge(spec.code, asked, points, held, held | reads, rules, found)
            _boxes_of_nothing(spec.code, spec, found)
    if items is None:
        # these run after every record's action, for whichever record it is
        found.unread.update(
            f"every record: {one.__module__}.{one.__qualname__}: runs after an "
            "action; not read"
            for one in record_actions._AFTER
            if _read(getattr(one, "__module__", None))
        )
    return (
        [
            f"{code}: {right} is asked in {where} and never looked up"
            for (code, right), where in sorted(found.unnamed.items())
        ]
        + sorted(found.nowhere),
        sorted(found.unread),
    )


def unnamed_rights() -> tuple[list[str], list[str]]:
    """``findings`` for a start: a fault of the check is said, never raised."""
    try:
        return findings()
    except Exception as error:  # a check never stops a live start
        return [], [f"the rights check itself failed: {type(error).__name__}: {error}"]
