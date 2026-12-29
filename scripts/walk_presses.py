"""Every press of every walk, read against what the page declares.

    python scripts/walk_presses.py [--unread] [name ...]

It reads ``tests/scenarios`` (the walks of ERP, Sub and the example) and holds
each press against the example app's declarations: the field, a needed field
left out, the reason, a choice that isn't offered, the right of the person who
presses, and a data object asked for records by id. No test is run and no
database is used: the app is composed, the walk's code is followed, never
called. What can't be judged this way is counted and said (``--unread`` names
each place), a module called straight among it: no page offers that call, so
nothing says a person could do it. Each call that is not a press is given the
class of the rule for honestly written walks (``CLASSES`` below); with
``--write`` the classes of each walk are kept for the journeys page. ``name``:
only the walk files whose name has one of these words.

It is a reader, not the product: a press it passes may still be refused when it
runs (what a person is offered can depend on the record and on settings).
"""

from __future__ import annotations

import ast
import copy
import gc
import importlib
import importlib.abc
import importlib.util
import inspect
import json
import logging
import sys
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import fields, is_dataclass, replace
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts import journey_register, walk_writes  # noqa: E402

SCENARIOS = ROOT / "tests" / "scenarios"
DEPTH = 16
MANY = 40

#: The rule for straight calls: each gets the first class that fits.
CLASSES = {
    "1": "a protection replaced",
    "3": "the program's own work",
    "4": "the edge of an outside system",
    "5": "only looks",
    "6": "a setting of a declared settings page",
    "7": "set-up before the first press",
    "8": "a step beside the page",
    "not judged": "not judged",
}
#: The kernel's list readers: what a list page itself reads with.
_PAGE_READERS = frozenset({"dotmac_kernel.dataset_query", "dotmac_kernel.lists"})
_READS = frozenset({"page", "records", "read"})
#: What bars "honestly written".
BARS = frozenset({"1", "8", "not judged"})
#: Protections the rule names: a walk that replaces one answers for the product.
_PROTECTIONS = frozenset(
    {
        "authorize_party",
        "has_account",
        "signed_in_viewer",
        "may_still_send",
        "confirm_worked",
        # the product's own "not offered yet" and "is charging on"
        "charging_on",
        "STOPS_READY",
        "AHEAD_READY",
        # the lock on charging and on stops for non-payment
        "PROVEN",
        "shut_by_code",
        "stops_shut",
        "throwaway_name",
        "_in_throwaway_database",
        "in_production",
        "reaches_real_people",
        "own_mail_reaches_nobody",
        "outside_paused",
        "charging_from",
    }
)
#: Drawing a page decides nothing: rights, record and fields are answered before
#: it. Known by the function replaced, never by its name (class 5).
_DRAWING = frozenset(
    {
        ("dotmac_kernel.templating", "render"),
        ("dotmac_staff_workspace.list_routes", "render_page"),
    }
)
#: The money check runs the queries of the exceptions page after the steps and
#: compares: it replaces and presses nothing (class 5). Only this one.
_MONEY_CHECK = ("dotmac_kernel.testing.money_checks", "assert_money_whole")
#: The page's own address, as ``app_address`` is the installation's.
_ADDRESSING = frozenset({("dotmac_kernel.web_surfaces", "surface_path")})
_DATABASE = ("dotmac_kernel.session_runtime", "_binding")
#: The edges the rule names (clock, connector, mail, storage), and where this
#: installation is reached from outside, by the name replaced.
_EDGES = frozenset(
    {
        "date",
        "datetime",
        "company_day",
        "discover",
        "connector_registry",
        "_CARRIER",
        "_PROVIDERS",
        "_mail",
        "confirmation_mail",
        "_Imap",
        "application_storage",
        "get_secret",
        "app_address",
        "outside_address",
        "typed_address",
    }
)
#: Edges whose name alone says too little: only where the module is this one.
_EDGES_OF = {
    "_now": ("dotmac_collections.chasing_job",),
    "partner": ("dotmac_fx_policy.rates",),
    "partners": ("dotmac_publishing.page", "dotmac_publishing.waiting"),
    "environment": ("dotmac_kernel.config",),
}


#: pytest's own fixtures, which no file has to make.
_PYTEST = frozenset(
    {
        "cache",
        "capfd",
        "capfdbinary",
        "caplog",
        "capsys",
        "capsysbinary",
        "monkeypatch",
        "pytestconfig",
        "record_property",
        "recwarn",
        "request",
        "tmp_path",
        "tmp_path_factory",
        "tmpdir",
        "tmpdir_factory",
    }
)


# -- what stops a walk at its first run, seen in the text ----------------------
def code_missing(action: Any, given: dict) -> bool:
    """The action asks the presser's own code and the press gives none."""
    return bool(action.confirm_self) and given.get("own_code", "") in ("", None)


def version_missing(action: Any, spec: Any, seen: Any, rules: Any) -> bool:
    """A record's action pressed without the version the page shows."""
    return (
        seen is None
        and action.on == "record"
        and spec.version is not None
        and (action.how is None or bool(rules[action.how].versioned))
    )


def _source_of(name: str) -> ast.Module | None:
    where = ROOT.joinpath(*name.split("."))
    for path in (where.with_suffix(".py"), where / "__init__.py"):
        if path.is_file():
            return ast.parse(path.read_text("utf-8"))
    return None


def _fixture(node: ast.stmt) -> bool:
    return isinstance(node, ast.FunctionDef) and any(
        "fixture" in ast.unparse(d) for d in node.decorator_list
    )


def _has(tree: ast.Module) -> set[str]:
    """The names a file makes as fixtures, imports, or gives a fixture's other
    name (``cast = online_cast``)."""
    found = {n.name for n in tree.body if isinstance(n, ast.FunctionDef) if _fixture(n)}
    for node in tree.body:
        if isinstance(node, ast.Import | ast.ImportFrom):
            found |= {a.asname or a.name.partition(".")[0] for a in node.names}
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        value = node.value
        made = isinstance(value, ast.Call) and "fixture" in ast.unparse(value.func)
        if made or (isinstance(value, ast.Name) and value.id in found):
            found |= {t.id for t in node.targets if isinstance(t, ast.Name)}
    return found


def _parametrized(node: ast.FunctionDef) -> set[str] | None:
    """The names a mark gives; ``None`` where they can't be read."""
    found: set[str] = set()
    for mark in node.decorator_list:
        if isinstance(mark, ast.Call) and ast.unparse(mark.func).endswith(
            "parametrize"
        ):
            try:
                said = ast.literal_eval(mark.args[0])
            except (ValueError, IndexError):
                return None
            names = said.split(",") if isinstance(said, str) else said
            found |= {name.strip() for name in names}
    return found


def _asks(node: ast.FunctionDef) -> list[str]:
    asked = node.args.args
    asked = asked[: len(asked) - len(node.args.defaults)] + node.args.kwonlyargs
    return [a.arg for a in asked]


def unmade_fixtures(
    tree: ast.Module,
    conftests: list[ast.Module],
    source_of: Callable[[str], ast.Module | None] = lambda name: None,
    unread: list[str] | None = None,
) -> list[tuple[ast.FunctionDef, str]]:
    """Each walk or fixture of a file, or fixture it imports, with a fixture it
    asks for that the file neither makes nor imports, and no ``conftests`` or
    pytest gives. ``unread`` takes what of this can't be read."""
    unread = [] if unread is None else unread
    has = _PYTEST | _has(tree)
    for one in conftests:
        has |= _has(one)
    asking: list[ast.FunctionDef] = [
        n
        for n in tree.body
        if isinstance(n, ast.FunctionDef)
        if n.name.startswith("test_") or _fixture(n)
    ]
    for node in tree.body:
        if not isinstance(node, ast.ImportFrom):
            continue
        if any(a.name == "*" for a in node.names):
            unread.append(f"all names of {node.module} are imported: not read")
        if not (node.module or "").startswith("tests"):
            continue
        theirs = source_of(node.module or "")
        if theirs is None:
            unread.append(f"{node.module}: its fixtures can't be read")
            continue
        wanted = {a.name for a in node.names}
        for made in theirs.body:
            if (
                isinstance(made, ast.FunctionDef)
                and made.name in wanted
                and _fixture(made)
            ):
                # said where this file takes it in
                asking.append(ast.copy_location(copy.copy(made), node))
    missing = []
    for node in asking:
        given = _parametrized(node)
        if given is None:
            unread.append(f"{node.name}: the marked names can't be read")
            continue
        missing += [(node, a) for a in _asks(node) if a not in has | given]
    return missing


class _Native(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    """A compiled part that isn't built here: composing only needs the import."""

    def find_spec(self, name, path=None, target=None):  # type: ignore[no-untyped-def]
        if not (name.startswith("dotmac_") and name.endswith("._native")):
            return None
        parent = importlib.util.find_spec(name.rpartition(".")[0])
        places = (parent.submodule_search_locations or []) if parent else []
        if any(
            p.name.startswith("_native.") and p.suffix in (".so", ".pyd")
            for place in places
            for p in Path(place).iterdir()
        ):
            return None
        return importlib.util.spec_from_loader(name, self)

    def create_module(self, spec):  # type: ignore[no-untyped-def]
        return MagicMock(__spec__=spec, __name__=spec.name, __path__=[])

    def exec_module(self, module):  # type: ignore[no-untyped-def]
        pass


class Unknown:
    """A value only a run has: an id, a date made from the clock."""

    def __repr__(self) -> str:
        return "?"

    def __bool__(self) -> bool:
        return False


U = Unknown()
#: A text a run makes: known to be filled.
TEXT = Unknown()


class Straight(Unknown):
    """What a module's class made with the session or a person: a service whose
    methods are calls straight into the module."""

    def __init__(self, said: str) -> None:
        self.said = said


#: A function of the kernel whose first argument is one of these acts on the
#: database or the person's work: called by a walk, it is called straight.
_ACTS_ON = frozenset({"db", "session", "ctx", "context"})


def _a_person(value: Any) -> bool:
    """The person who presses, or something of theirs (their session)."""
    if isinstance(value, Actor | Straight):
        return True
    return isinstance(value, tuple) and bool(value) and value[0] == "actor"


def _acts(func: Any) -> bool:
    try:
        first = next(iter(inspect.signature(func).parameters), "")
    except (TypeError, ValueError):
        return False
    return first in _ACTS_ON


class Browsing:
    """What the reader knows of one browser of a walk."""

    def __init__(self) -> None:
        self.signed = False


class Page(Unknown):
    """A page a browser opened or was answered with."""

    def __init__(self, browser: Browsing) -> None:
        self.browser = browser


class Client(Unknown):
    """A browser's own HTTP client: it looks; what it posts is past the page."""


_PAST_THE_PAGE = frozenset({"post", "put", "patch", "delete", "request"})


def past_the_page(receiver: Any, attr: str) -> bool:
    return isinstance(receiver, Client) and attr in _PAST_THE_PAGE


def sent(browser: Browsing, page: Any, action: Any, fields: set[str]) -> str:
    """What ``Browser.send`` is. ``press``: the page's own hand, only for a page
    this same browser opened or was answered with, by a browser the sign-in
    page itself signed in. ``sign-in``: that page's own forms. ``open``: a
    visitor's form, no press and no write of the walk's. ``not judged``: a page
    this browser didn't get, a staff page's form without a sign-in, or an
    address only a run knows."""
    if not isinstance(page, Page) or page.browser is not browser:
        return "not judged"
    if not isinstance(action, str):
        return "not judged"
    if action.endswith("/login"):
        if {"username", "password"} <= fields:
            browser.signed = True
        return "sign-in"
    if not browser.signed and action.startswith("/admin"):
        return "not judged"
    return "press" if browser.signed else "open"


class Read(Unknown):
    """What the walk read from the session itself: a value set on it is stored
    when the block ends, so it is a write beside the page."""


def _holds_person(value: Any) -> bool:
    """The person, or their session: not merely an id or a date of theirs."""
    if isinstance(value, Actor | Straight):
        return True
    return (
        isinstance(value, tuple)
        and len(value) == 3
        and value[0] == "actor"
        and value[2] in ("db", "can")
    )


class Actor:
    """The ``ctx`` a walk holds: who presses."""

    def __init__(
        self, who: str, rights: Any = U, *, hired: bool = False, aud: str = "staff"
    ) -> None:
        self.who, self.rights, self.hired, self.aud = who, rights, hired, aud


class Func:
    def __init__(self, node: Any, names: dict, module: Any) -> None:
        self.node, self.names, self.module = node, names, module


class Instance:
    def __init__(self, cls: type) -> None:
        self.cls, self.attrs = cls, {}


def _said(value: Any, depth: int = 0) -> str:
    """An argument as text, for telling two calls apart."""
    if isinstance(value, Actor):
        rights = value.rights
        said = sorted(rights) if isinstance(rights, set | frozenset) else rights
        return f"<{value.who} {said} {value.aud}>"
    if depth > 4:
        return "..."
    if isinstance(value, dict):
        inner = ",".join(
            f"{_said(k, depth + 1)}:{_said(v, depth + 1)}" for k, v in value.items()
        )
        return f"{{{inner}}}"
    if isinstance(value, list | tuple):
        inner = ",".join(_said(v, depth + 1) for v in value[:MANY])
        return f"[{inner}]"
    if isinstance(value, str | int | float | bool | type) or value is None:
        return repr(value)
    if value is U or value is TEXT:
        return "?"
    return f"{type(value).__name__}@{id(value)}"


class _Param:
    def __init__(self, values: list) -> None:
        self.values = values


class Reader:
    def __init__(self) -> None:
        from dotmac_kernel import (
            doctype,
            doctype_resource,
            list_action,
            lists,
            record_actions,
            role_pack,
        )
        from dotmac_kernel.permissions import STAFF_ROLE, active_permissions
        from dotmac_kernel.testing import samples
        from dotmac_staff_workspace.packs import standard_pack

        self.doctype, self.res = doctype, doctype_resource
        self.lists, self.samples = lists, samples
        self.record_actions, self.list_action = record_actions, list_action
        pack = standard_pack()
        both = {c for r in pack.roles for c in r.rights if c in pack.waiting}
        # a pack that says both can't be applied at all; read here as if the
        # right waits, so that the rest can still be judged
        self.with_opened = role_pack.with_opened
        placed = role_pack.place(
            replace(
                pack,
                roles=tuple(
                    replace(r, rights=tuple(c for c in r.rights if c not in both))
                    for r in pack.roles
                ),
            )
        )
        catalogue = active_permissions()
        self.catalogue = catalogue
        staff = placed.roles.get(STAFF_ROLE, frozenset())
        self.roles = {slug: got | staff for slug, got in placed.roles.items()}
        self.findings: list[tuple[str, str, str]] = []
        self.unread: list[tuple[str, str]] = []
        self.judged: Counter[str] = Counter()
        self.trees: dict[str, dict[tuple[str, int], Any]] = {}
        self.at = ""
        self.refused = 0
        self.done: dict = {}
        self.yielded: list[list] = []
        self.nobody: list[str] = []
        #: The walk case being read, and what each case was found to do.
        self.case = ""
        self.done_cases: set[str] = set()
        self.pressed_yet = False
        self.calls: dict[str, list[tuple[str, str, str, frozenset]]] = {}
        self.typed: set[str] = set()
        self.found: set[str] = set()
        self.new_of: dict[str, set[str]] = {}
        manifests = importlib.import_module("app.example.main").app
        self.settings, self.programs = _declared(manifests)
        for code in sorted(both):
            self.findings.append(
                (
                    "pack",
                    "packs/standard.toml",
                    f"{code} waits and is given: the pack can't be applied, so "
                    "every walk with a hired person stops",
                )
            )

    # -- saying ------------------------------------------------------------
    def find(self, what: str, words: str) -> None:
        found = (what, self.at, words)
        self.found.add(self.case)
        if found not in self.findings:
            self.findings.append(found)

    def classed(self, cls: str, said: str, kinds: frozenset = frozenset()) -> None:
        """One call that is not a press, in the class the rule gives it. ``w``:
        a write before the first press, judged once every walk is read."""
        held = (cls, self.at, said, kinds)
        calls = self.calls.setdefault(self.case, [])
        if held not in calls:
            calls.append(held)
        if cls == "not judged":
            self.cannot(f"not judged: {said}")

    def wrote(self, said: str, kinds: frozenset = frozenset()) -> None:
        early = not self.pressed_yet and kinds
        self.classed("w" if early else "8", said, kinds)

    def replaced(self, target: Any, name: Any, replacement: Any) -> None:
        module = getattr(target, "__name__", type(target).__name__)
        said = f"{module}.{name} replaced"
        real = getattr(target, name, None) if isinstance(name, str) else None
        function = (
            getattr(real, "__module__", None),
            getattr(real, "__qualname__", None),
        )
        if not isinstance(name, str):
            self.classed("not judged", "a replaced name only a run knows")
        elif function in _DRAWING:
            self.classed("5", said)
        elif function in _ADDRESSING:
            self.classed("4", said)
        elif (module, name) == _DATABASE and self.at.startswith("browser.py:"):
            # which database the application talks to, for the browser alone
            self.classed("4", said)
        elif name in _PROTECTIONS:
            self.classed("1", said)
        elif name in _EDGES or (
            str(getattr(target, "__name__", None) or type(target).__module__)
            in _EDGES_OF.get(name, ())
        ):
            self.classed("4", said)
        else:
            self.classed("not judged", said)

    def viewer(self, may: Any) -> None:
        """A list or report reader's viewer: the right it is asked must be the
        person's own (``ctx.can``), never an answer the walk gives."""
        if isinstance(may, tuple) and bool(may) and may[0] == "actor":
            return
        where = getattr(may, "__module__", "") or ""
        if (
            isinstance(may, Func)
            or where.startswith("tests.")
            or (isinstance(getattr(may, "__self__", None), set | frozenset))
        ):
            self.classed("1", "a right check answered by the walk (Viewer)")
        else:
            self.classed("not judged", "a Viewer whose right check is not known")

    def setting(self, spec_or_key: Any, domain: Any = None) -> None:
        key = getattr(spec_or_key, "key", spec_or_key)
        area = getattr(spec_or_key, "domain", domain)
        area = getattr(area, "value", getattr(area, "name", area))
        if not isinstance(key, str) or not isinstance(area, str):
            self.classed("not judged", "a setting whose key only a run knows")
        elif (area, key) in self.settings:
            self.classed("6", f"setting {area}.{key}")
        else:
            self.classed("8", f"setting {area}.{key}, on no settings page")

    def kinds_of(self, effect: walk_writes.Effect) -> frozenset:
        """The record kinds written; empty where one of them can't be named."""
        said = []
        for model in effect.models:
            kind = self.doctype.kind_of(model.__table__)
            if kind is None:
                return frozenset()
            said.append(kind.code)
        return frozenset(said) if effect.whole else frozenset()

    def called(self, func: Any, qualified: str, given: list) -> None:
        """A product function the walk calls that is no press."""
        person = any(
            isinstance(a, Actor)
            or (isinstance(a, tuple) and bool(a) and a[0] == "actor")
            for a in given
        )
        real = inspect.unwrap(getattr(func, "__func__", func))
        here = f"{getattr(real, '__module__', '')}:{getattr(real, '__qualname__', '')}"
        if here in self.programs and not person:
            self.classed("3", qualified)
            return
        effect = walk_writes.effect(real)
        if effect.writes is False:
            self.classed("5", qualified)
        elif effect.writes is None:
            self.classed("not judged", qualified)
        else:
            self.wrote(qualified, self.kinds_of(effect))

    def cannot(self, why: str) -> None:
        if (why, self.at) not in self.unread:
            self.unread.append((why, self.at))

    # -- the walk's own code -----------------------------------------------
    def def_of(self, func: Any) -> Func | None:
        """The source of a function or class of the scenarios, as we follow it."""
        real = inspect.unwrap(func)
        name = getattr(real, "__module__", "") or ""
        # second_person reads the product's source; it presses nothing
        if not name.startswith("tests.scenarios") or name.endswith("second_person"):
            return None
        module = sys.modules[name]
        if name not in self.trees:
            tree = ast.parse(Path(module.__file__).read_text("utf-8"))
            self.trees[name] = {
                (n.name, n.lineno): n
                for n in tree.body
                if isinstance(n, ast.FunctionDef | ast.ClassDef)
            }
        for (said, _), node in self.trees[name].items():
            if said == real.__name__:
                return Func(node, {}, module)
        return None

    def bind(self, func: Func, args: list, kwargs: dict, run: int) -> dict:
        spec = func.node.args
        names = dict(func.names)
        positional = [*spec.posonlyargs, *spec.args]
        defaults = [None] * (len(positional) - len(spec.defaults)) + list(spec.defaults)
        for index, (arg, default) in enumerate(zip(positional, defaults, strict=True)):
            if index < len(args):
                names[arg.arg] = args[index]
            elif arg.arg in kwargs:
                names[arg.arg] = kwargs.pop(arg.arg)
            else:
                names[arg.arg] = (
                    U if default is None else self.value(default, {}, func.module, run)
                )
        if spec.vararg:
            names[spec.vararg.arg] = tuple(args[len(positional) :])
        for arg, default in zip(spec.kwonlyargs, spec.kw_defaults, strict=True):
            if arg.arg in kwargs:
                names[arg.arg] = kwargs.pop(arg.arg)
            else:
                names[arg.arg] = (
                    U if default is None else self.value(default, {}, func.module, run)
                )
        if spec.kwarg:
            names[spec.kwarg.arg] = dict(kwargs)
        return names

    def follow(self, func: Func, args: list, kwargs: dict, depth: int) -> Any:
        if depth > DEPTH:
            self.cannot("functions call each other too deep")
            return U
        if isinstance(func.node, ast.Lambda):
            names = self.bind(func, args, kwargs, depth)
            return self.value(func.node.body, names, func.module, depth)
        if not isinstance(func.node, ast.FunctionDef):
            return U
        # one helper with the same arguments is read once a walk
        key = (id(func.node), self.refused > 0, _said(args), _said(kwargs))
        if key in self.done:
            return self.done[key]
        self.done[key] = U
        names = self.bind(func, args, kwargs, depth)
        out: list = []
        self.yielded.append(out)
        try:
            self.body(func.node.body, names, func.module, depth, out)
        finally:
            self.yielded.pop()
        result = out[0] if out else U
        self.done[key] = result
        if isinstance(result, Instance) and _is_browser(result.cls):
            del self.done[key]  # each browser opened is another one
        return result

    def body(
        self, stmts: list, names: dict, module: Any, depth: int, out: list
    ) -> None:
        for s in stmts:
            self.statement(s, names, module, depth, out)

    def statement(
        self, s: Any, names: dict, module: Any, depth: int, out: list
    ) -> None:
        def value(node: Any) -> Any:
            return self.value(node, names, module, depth)

        rel = Path(module.__file__).name
        self.at = f"{rel}:{s.lineno}"
        if isinstance(s, ast.FunctionDef):
            names[s.name] = Func(s, names, module)
        elif isinstance(s, ast.Assign | ast.AnnAssign):
            if s.value is None:
                return
            got = value(s.value)
            for target in s.targets if isinstance(s, ast.Assign) else [s.target]:
                self.store(target, got, names, module, depth)
        elif isinstance(s, ast.AugAssign):
            got = value(s.value)
            if isinstance(s.target, ast.Name):
                held = names.get(s.target.id, U)
                if isinstance(held, dict) and isinstance(got, dict):
                    names[s.target.id] = held | got
                else:
                    names[s.target.id] = U
        elif isinstance(s, ast.Expr):
            value(s.value)
        elif isinstance(s, ast.Return):
            got = U if s.value is None else value(s.value)
            if not out:
                out.append(got)
        elif isinstance(s, ast.If):
            test = value(s.test)
            if isinstance(test, Unknown) or isinstance(test, Actor):
                self.body(s.body, names, module, depth, out)
                self.body(s.orelse, names, module, depth, out)
            else:
                self.body(s.body if test else s.orelse, names, module, depth, out)
        elif isinstance(s, ast.For):
            over = value(s.iter)
            if isinstance(over, dict):
                over = list(over)
            if isinstance(over, list | tuple | set | frozenset) and len(over) <= MANY:
                for item in over:
                    self.store(s.target, item, names, module, depth)
                    self.body(s.body, names, module, depth, out)
            else:
                self.store(s.target, U, names, module, depth)
                self.body(s.body, names, module, depth, out)
            self.body(s.orelse, names, module, depth, out)
        elif isinstance(s, ast.While):
            value(s.test)
            self.body(s.body, names, module, depth, out)
        elif isinstance(s, ast.With):
            raises = 0
            for item in s.items:
                expr = item.context_expr
                if isinstance(expr, ast.Call) and ast.unparse(expr.func) in (
                    "pytest.raises",
                ):
                    raises += 1
                    continue
                got = value(expr)
                if item.optional_vars is not None:
                    self.store(item.optional_vars, got, names, module, depth)
            self.refused += raises
            try:
                self.body(s.body, names, module, depth, out)
            finally:
                self.refused -= raises
        elif isinstance(s, ast.Try):
            # a press inside may be one the walk expects to be refused
            caught = bool(s.handlers)
            self.refused += caught
            try:
                self.body(s.body, names, module, depth, out)
            finally:
                self.refused -= caught
            for handler in s.handlers:
                self.body(handler.body, names, module, depth, out)
            self.body(s.orelse, names, module, depth, out)
            self.body(s.finalbody, names, module, depth, out)
        elif isinstance(s, ast.Assert):
            value(s.test)
        elif isinstance(s, ast.Raise) and s.exc is not None:
            value(s.exc)

    def store(
        self, target: Any, got: Any, names: dict, module: Any, depth: int
    ) -> None:
        if isinstance(target, ast.Name):
            names[target.id] = got
        elif isinstance(target, ast.Tuple | ast.List):
            parts = (
                list(got)
                if isinstance(got, list | tuple) and len(got) == len(target.elts)
                else [U] * len(target.elts)
            )
            for one, part in zip(target.elts, parts, strict=True):
                self.store(one, part, names, module, depth)
        elif isinstance(target, ast.Subscript):
            held = self.value(target.value, names, module, depth)
            key = self.value(target.slice, names, module, depth)
            if isinstance(held, dict) and not isinstance(key, Unknown):
                held[key] = got
        elif isinstance(target, ast.Attribute):
            held = self.value(target.value, names, module, depth)
            if isinstance(held, Instance):
                held.attrs[target.attr] = got
            elif isinstance(held, Read):
                self.classed("8", f"{ast.unparse(target)} set in the walk")

    # -- expressions -------------------------------------------------------
    def value(self, n: Any, names: dict, module: Any, depth: int) -> Any:
        def value(node: Any) -> Any:
            return self.value(node, names, module, depth)

        if isinstance(n, ast.Yield):
            got = U if n.value is None else value(n.value)
            if self.yielded and not self.yielded[-1]:
                self.yielded[-1].append(got)
            return U
        if isinstance(n, ast.Constant):
            return n.value
        if isinstance(n, ast.Name):
            if n.id in names:
                return names[n.id]
            if n.id in vars(module):
                return vars(module)[n.id]
            return getattr(__builtins__, n.id, None) if False else _builtin(n.id)
        if isinstance(n, ast.Tuple | ast.List | ast.Set):
            out: list = []
            for e in n.elts:
                if isinstance(e, ast.Starred):
                    more = value(e.value)
                    out.extend(more if isinstance(more, list | tuple) else [U])
                else:
                    out.append(value(e))
            if isinstance(n, ast.Tuple):
                return tuple(out)
            return out
        if isinstance(n, ast.Dict):
            made: dict = {}
            for k, v in zip(n.keys, n.values, strict=True):
                if k is None:
                    more = value(v)
                    if isinstance(more, dict):
                        made.update(more)
                    else:
                        made[U] = U
                else:
                    made[value(k)] = value(v)
            return made
        if isinstance(n, ast.JoinedStr):
            parts = []
            for p in n.values:
                if isinstance(p, ast.Constant):
                    parts.append(p.value)
                else:
                    got = value(p.value)
                    if not isinstance(got, str) or p.format_spec is not None:
                        return TEXT
                    parts.append(got)
            return "".join(parts)
        if isinstance(n, ast.BinOp):
            left, right = value(n.left), value(n.right)
            if isinstance(n.op, ast.BitOr):
                if isinstance(left, dict) and isinstance(right, dict):
                    return left | right
                if isinstance(left, set | frozenset) and isinstance(
                    right, set | frozenset
                ):
                    return frozenset(left) | frozenset(right)
            if isinstance(n.op, ast.Add):
                for kinds in ((tuple,), (list,), (str,)):
                    if isinstance(left, kinds) and isinstance(right, kinds):
                        return left + right
                if isinstance(left, str) or isinstance(right, str):
                    return TEXT
            return U
        if isinstance(n, ast.Attribute):
            held = value(n.value)
            if isinstance(held, Instance):
                if n.attr in held.attrs:
                    return held.attrs[n.attr]
                found = inspect.getattr_static(held.cls, n.attr, None)
                if inspect.isfunction(found):
                    node = self.method(held.cls, n.attr)
                    if node is not None:
                        return ("method", held, node)
                return U
            if isinstance(held, Actor):
                return ("actor", held, n.attr)
            if isinstance(held, Straight):
                return Straight(f"{held.said}.{n.attr}")
            if isinstance(held, Read):
                return held
            if isinstance(held, Unknown):
                return U
            try:
                return getattr(held, n.attr)
            except Exception:
                return U
        if isinstance(n, ast.Subscript):
            held, key = value(n.value), value(n.slice)
            if isinstance(held, dict | list | tuple) and not isinstance(key, Unknown):
                try:
                    return held[key]
                except Exception:
                    return U
            return U
        if isinstance(n, ast.Call):
            return self.call(n, names, module, depth)
        if isinstance(n, ast.IfExp):
            test = value(n.test)
            if isinstance(test, Unknown):
                one, two = value(n.body), value(n.orelse)
                return one if not isinstance(one, Unknown) else two
            return value(n.body if test else n.orelse)
        if isinstance(n, ast.Lambda):
            return Func(n, names, module)
        if isinstance(n, ast.DictComp | ast.ListComp | ast.SetComp | ast.GeneratorExp):
            return self.comprehension(n, names, module, depth)
        if isinstance(n, ast.Starred):
            return value(n.value)
        if isinstance(n, ast.NamedExpr):
            got = value(n.value)
            names[n.target.id] = got
            return got
        if isinstance(n, ast.Compare):
            left, rights = value(n.left), [value(c) for c in n.comparators]
            if len(rights) == 1 and not any(
                isinstance(v, Unknown) for v in (left, rights[0])
            ):
                op = n.ops[0]
                try:
                    if isinstance(op, ast.Eq):
                        return left == rights[0]
                    if isinstance(op, ast.NotEq):
                        return left != rights[0]
                    if isinstance(op, ast.In):
                        return left in rights[0]
                    if isinstance(op, ast.Is):
                        return left is rights[0]
                    if isinstance(op, ast.IsNot):
                        return left is not rights[0]
                except Exception:
                    return U
            return U
        if isinstance(n, ast.BoolOp):
            # the value itself is what `a or b` gives, not yes or no
            either = isinstance(n.op, ast.Or)
            got = U
            for at, part in enumerate(n.values):
                got = value(part)
                if isinstance(got, Unknown):
                    for rest in n.values[at + 1 :]:
                        value(rest)
                    return U
                if bool(got) is either:
                    break
            return got
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.Not):
            got = value(n.operand)
            return U if isinstance(got, Unknown) else not got
        for child in ast.iter_child_nodes(n):
            if isinstance(child, ast.expr):
                value(child)
        return U

    def method(self, cls: type, name: str) -> Func | None:
        found = self.def_of(cls)
        if found is None:
            return None
        for node in found.node.body:
            if isinstance(node, ast.FunctionDef) and node.name == name:
                return Func(node, {}, found.module)
        return None

    def comprehension(self, n: Any, names: dict, module: Any, depth: int) -> Any:
        rows: list = []

        def turn(at: int, held: dict) -> None:
            if at == len(n.generators):
                if isinstance(n, ast.DictComp):
                    rows.append(
                        (
                            self.value(n.key, held, module, depth),
                            self.value(n.value, held, module, depth),
                        )
                    )
                else:
                    rows.append(self.value(n.elt, held, module, depth))
                return
            gen = n.generators[at]
            over = self.value(gen.iter, held, module, depth)
            if isinstance(over, dict):
                over = list(over)
            if not isinstance(over, list | tuple | set | frozenset) or (
                len(over) > MANY * 20
            ):
                over = [U]
            for item in over:
                inner = dict(held)
                self.store(gen.target, item, inner, module, depth)
                kept = [self.value(c, inner, module, depth) for c in gen.ifs]
                if all(isinstance(k, Unknown) or k for k in kept):
                    turn(at + 1, inner)

        turn(0, dict(names))
        if isinstance(n, ast.DictComp):
            return dict(rows)
        if isinstance(n, ast.SetComp):
            return set(rows)
        return rows

    def call(self, n: ast.Call, names: dict, module: Any, depth: int) -> Any:
        rel = Path(module.__file__).name
        at = f"{rel}:{n.lineno}"
        func = self.value(n.func, names, module, depth)
        args: list = []
        for a in n.args:
            got = self.value(a, names, module, depth)
            if isinstance(a, ast.Starred):
                args.extend(got if isinstance(got, list | tuple) else [U])
            else:
                args.append(got)
        kwargs: dict = {}
        open_names = False
        for k in n.keywords:
            got = self.value(k.value, names, module, depth)
            if k.arg is None:
                if isinstance(got, dict):
                    kwargs.update({a: b for a, b in got.items() if a is not U})
                    open_names = open_names or U in got
                else:
                    open_names = True
            else:
                kwargs[k.arg] = got
        self.at = at
        if isinstance(n.func, ast.Attribute):
            receiver = n.func.value
            if ast.unparse(receiver) == "monkeypatch" and n.func.attr == "setattr":
                if len(args) == 3:
                    self.replaced(args[0], args[1], args[2])
                else:
                    self.classed("not judged", "a name replaced by its address")
                return U
            if walk_writes.is_session(receiver):
                attr = n.func.attr
                statement = attr == "execute" and any(
                    isinstance(x, ast.Call)
                    and ast.unparse(x.func).rpartition(".")[2]
                    in ("insert", "update", "delete", "text")
                    for a in n.args
                    for x in ast.walk(a)
                )
                if attr in walk_writes.SESSION_WRITES or statement:
                    # the walk writes the table itself (D-1429)
                    self.classed("8", f"{ast.unparse(n.func)} in the walk")
                    return U
                return Read()
        if isinstance(n.func, ast.Attribute) and n.func.attr == "records":
            said = ast.unparse(n.func.value)
            if said.endswith("data.reader"):
                self.find("records", f"{said}.records: a data object has no records")
        if ast.unparse(n.func) == "pytest.param":
            return _Param(args)
        if isinstance(n.func, ast.Attribute) and n.func.attr in _PAST_THE_PAGE:
            if isinstance(n.func.value, ast.Name | ast.Attribute) and past_the_page(
                self.value(n.func.value, names, module, depth), n.func.attr
            ):
                self.classed("8", f"{ast.unparse(n.func)}: past the page")
                return U
        if isinstance(func, Read):
            return func  # ``.one()`` of what was read
        if isinstance(func, tuple) and func and func[0] == "actor":
            return U
        if isinstance(func, tuple) and func and func[0] == "method":
            _, held, node = func
            if _is_browser(held.cls) and node.node.name in ("open", "send"):
                return self.browse(held, node.node.name, args, kwargs)
            return self.follow(node, [held, *args], kwargs, depth + 1)
        if isinstance(func, Func):
            return self.follow(func, args, kwargs, depth + 1)
        given = [*args, *kwargs.values()]
        if isinstance(func, Straight):
            found = _named(func.said)
            if found is None:
                self.classed("not judged", func.said)
            else:
                self.called(found, func.said, given)
            return U
        if isinstance(func, Unknown):
            if any(_holds_person(a) for a in given):
                said = ast.unparse(n.func)
                self.classed("not judged", f"a call that can't be followed: {said}")
            return U
        owner = getattr(func, "__self__", None)
        if type(owner) in (dict, list, set, frozenset, str, tuple):
            # a method of a plain value: what is added to a list is kept
            if any(isinstance(a, Unknown) for a in args) and func.__name__ != "get":
                return U
            try:
                return func(*args, **kwargs)
            except Exception:
                return U
        real = inspect.unwrap(func) if callable(func) else func
        where = getattr(real, "__module__", "") or ""
        name = getattr(real, "__name__", "")
        if where == "cast":
            return self.cast_call(name, args, kwargs)
        if name == "Viewer" and where.startswith("dotmac_"):
            self.viewer(args[1] if len(args) > 1 else kwargs.get("may", U))
            return U
        if (where, name) == ("dotmac_kernel.testing.commands", "planted"):
            if len(args) == 3:
                self.replaced(args[0], args[1], args[2])
            return U
        if (where, name) == ("dotmac_kernel.settings_resolver", "upsert_by_key"):
            self.setting(args[2] if len(args) > 2 else U, args[1] if args else U)
            return U
        if (where, name) == ("tests.scenarios.journey", "play"):
            self.play(args, kwargs, depth)
            return U
        handled = _PRESSES.get((where, name))
        if handled is not None:
            self.press(handled, args, kwargs, open_names)
            return U
        if (where, name) in _LOOKUPS:
            # a question to the declarations: asked for real
            if any(isinstance(a, Unknown) for a in args):
                return U
            try:
                return func(*args)
            except Exception:
                return U
        if where == "tests.scenarios.people" and name == "Cast":
            return _CastSelf
        if where.startswith("tests.scenarios"):
            if isinstance(real, type):
                if issubclass(real, BaseException):
                    return U
                made = Instance(real)
                if is_dataclass(real):
                    named = [f.name for f in fields(real)]
                    made.attrs.update(zip(named, args, strict=False))
                    made.attrs.update(kwargs)
                node = self.method(real, "__init__")
                if node is not None:
                    self.follow(node, [made, *args], kwargs, depth + 1)
                if _is_browser(real):
                    made.attrs["client"] = Client()
                    made.attrs["browsing"] = Browsing()
                return made
            found = self.def_of(real)
            if found is not None:
                return self.follow(found, args, kwargs, depth + 1)
        if where == "dotmac_kernel.testing.kind_conformance" or any(
            func is f for f in _SAFE
        ):
            if any(isinstance(a, Unknown) for a in args):
                return U
            try:
                return func(*args, **kwargs)
            except Exception:
                return U
        for one in given:
            if isinstance(one, Func) and not isinstance(one.node, ast.Lambda):
                self.follow(one, [], {}, depth + 1)
        return self.straight(real, where, name, given)

    def browse(self, held: Any, how: str, args: list, kwargs: dict) -> Page:
        browser = held.attrs.setdefault("browsing", Browsing())
        if how == "send":
            page, action = [*args, U, U][:2]
            said = sent(browser, page, action, set(kwargs))
            # anything sent ends the set-up: a later straight write is no set-up
            self.pressed_yet = True
            if said == "not judged":
                self.classed(
                    "not judged",
                    "a form sent from a page not this browser's, or unsigned",
                )
            elif said == "press":
                self.judged["a page's form sent by a signed-in browser"] += 1
            else:
                self.judged["a visitor's form sent"] += 1
        return Page(browser)

    def straight(self, real: Any, where: str, name: str, given: list) -> Any:
        """A call the reader doesn't know as a press: said where it reaches a
        module or acts with a person's work, never passed in silence."""
        ours = where.startswith(("dotmac_", "app."))
        kernel = where.startswith(("dotmac_kernel", "dotmac_ui"))
        with_person = any(_a_person(a) for a in given)
        qualified = f"{where}.{getattr(real, '__qualname__', name)}"
        if ours and isinstance(real, type):
            # a value is made without a session; a service is given one
            return Straight(qualified) if with_person else U
        if with_person and where in _PAGE_READERS and name in _READS:
            # the reading the list's own page does, as this person
            self.judged["a page's own reading"] += 1
            return U
        if with_person and (where, name) == ("dotmac_kernel.record_actions", "offers"):
            # what draws a record page's buttons, asked as this person
            self.judged["a page's own reading"] += 1
            return U
        if (where, name) == _MONEY_CHECK:
            self.classed("5", qualified)
        elif ours and (not kernel or with_person or _acts(real)):
            self.called(real, qualified, given)
        elif not ours and any(_holds_person(a) for a in given):
            self.classed("not judged", f"a call that can't be followed: {qualified}")
        return U

    def cast_call(self, how: str, args: list, kwargs: dict) -> Any:
        """The walk's ``cast``: its blocks say who presses; its other helpers
        set things straight, and are classed as what they do."""
        first = args[0] if args else U
        if how in ("person", "hired", "close"):
            return U  # the people of the walk themselves
        if how == "run_job":
            self.classed("3", "cast.run_job")
            return U
        if how == "switch_on":
            self.setting(first)
            return U
        if how in ("suppliers_see", "contractor"):
            people = importlib.import_module("tests.scenarios.people")
            if how == "suppliers_see":
                self.setting(people.SUPPLIERS_SEE)
            else:
                self.setting(people.CONTRACTORS_SEE)
                kind = self.doctype.kind_of(people.SupplierContract.__table__)
                said = frozenset() if kind is None else frozenset({kind.code})
                self.wrote("cast.contractor adds a supplier contract", said)
            return U
        return self.signed_in(how, args, kwargs)

    def opened(self, rights: Any) -> Any:
        """A right that gives another counts as holding it."""
        if not isinstance(rights, set | frozenset | list | tuple):
            return U
        known = set(self.catalogue.codes())
        return frozenset(self.with_opened(self.catalogue, known & set(rights))) | (
            frozenset(r for r in rights if isinstance(r, str))
        )

    def play(self, args: list, kwargs: dict, depth: int) -> None:
        """A money walk's steps: each is pressed with the rights it names."""
        steps = args[1] if len(args) > 1 else kwargs.get("steps")
        if not isinstance(steps, list | tuple):
            self.cannot("a money walk's steps are only known at a run")
            return
        for step in steps:
            if not isinstance(step, Instance) and not hasattr(step, "run"):
                self.cannot("a money walk's step is only known at a run")
                continue
            said = step.attrs if isinstance(step, Instance) else vars(step)
            run = said.get("run")
            ctx = Actor(
                f"step {said.get('name', '?')}", self.opened(said.get("rights", ()))
            )
            if isinstance(run, Func):
                self.follow(run, [ctx, U, TEXT], {}, depth + 1)
            elif callable(run) and (found := self.def_of(run)) is not None:
                self.follow(found, [ctx, U, TEXT], {}, depth + 1)
            else:
                self.cannot("a money walk's step is only known at a run")

    def signed_in(self, how: str, args: list, kwargs: dict) -> Actor:
        who = args[0] if args and isinstance(args[0], str) else "?"
        if how == "acting" and who == "first administrator":
            # they are made super administrator when the pack is applied
            return Actor(who, frozenset(self.catalogue.codes()), hired=True)
        if how == "acting":
            role = args[1] if len(args) > 1 else kwargs.get("role", U)
            if isinstance(role, str):
                if role not in self.roles:
                    self.find("role", f"the pack has no role {role}")
                return Actor(who, self.opened(self.roles.get(role, U)), hired=True)
            return Actor(who, U, hired=True)
        if how == "staff":
            rights = args[1] if len(args) > 1 else kwargs.get("rights", U)
            return Actor(who, self.opened(rights))
        if how == "outside":
            aud = args[0] if args and isinstance(args[0], str) else U
            return Actor("outside", U, aud=aud)
        return Actor(who)

    # -- the presses -------------------------------------------------------
    def press(self, how: str, args: list, kwargs: dict, open_names: bool) -> None:
        self.pressed_yet = True
        if self.refused:
            self.judged["pressed to be refused (not judged)"] += 1
            return
        try:
            getattr(self, f"_{how}")(args, kwargs, open_names)
        except self.samples.NotOffered as said:
            self.find("field", str(said))
        except Exception as exc:  # a reader that stumbles says so
            self.cannot(f"the reader stumbled: {type(exc).__name__}: {exc}"[:200])

    def kind(self, code: Any) -> Any:
        if not isinstance(code, str):
            return None
        item = self.samples.resource_of_kind(code)
        if item is None:
            self.find("kind", f"no resource for {code}")
        return item

    def right(self, ctx: Any, wanted: Any, what: str) -> None:
        if not isinstance(ctx, Actor) or not isinstance(
            ctx.rights, set | frozenset | list | tuple
        ):
            self.judged["right not judged: who presses is not known"] += 1
            self.typed.add(self.case)
            self.nobody.append(f"{self.at}  {what}")
            return
        missing = sorted(w for w in self.lists.rights_of(wanted) if w not in ctx.rights)
        if missing:
            who = "role" if ctx.hired else "hand-picked rights"
            self.find(
                "right" if ctx.hired else "right (hand-picked)",
                f"{what}: {ctx.who}'s {who} lack {', '.join(missing)}",
            )
        if not ctx.hired:
            self.typed.add(self.case)
        self.judged[
            "right judged against a role"
            if ctx.hired
            else "right judged against hand-picked rights"
        ] += 1

    def names(
        self,
        what: str,
        offered: Any,
        needed: Any,
        given: Any,
        open_names: bool = False,
    ) -> bool:
        if not isinstance(given, dict):
            self.cannot(f"{what}: what is given is only known at a run")
            return False
        if U in given or open_names or any(isinstance(k, Unknown) for k in given):
            self.cannot(f"{what}: a name is only known at a run")
            given = {k: v for k, v in given.items() if isinstance(k, str)}
            needed = ()
        held = {
            k: ("" if v is None or (isinstance(v, str) and v == "") else "-")
            for k, v in given.items()
        }
        self.samples.pressed(what, offered=offered, needed=needed, given=held)
        self.judged["names judged"] += 1
        return True

    def choice(self, what: str, name: str, options: Any, got: Any) -> None:
        if not options or not isinstance(got, str) or got == "":
            return
        if got not in options:
            said = ", ".join(map(str, options))
            self.find("choice", f"{what}: {name}={got!r} is not offered ({said})")
        self.judged["choices judged"] += 1

    def action_fields(self, what: str, spec: Any, given: dict) -> None:
        for f in spec.fields:
            options = f.options
            if isinstance(options, list | tuple):
                self.choice(
                    what, f.name, [o[0] for o in options], given.get(f.name, "")
                )

    def _new(
        self,
        ctx: Any,
        code: Any,
        given: Any,
        lines: Any,
        open_names: bool,
        *,
        filled: bool,
    ) -> None:
        item = self.kind(code)
        if item is None:
            if not isinstance(code, str):
                self.cannot("a new record of a kind only known at a run")
            return
        self.new_of.setdefault(code, set()).add(self.case)
        what = f"{code}.create"
        spec = item.kind.declared.spec.action("create")
        given = {} if given is None else given
        needed = ()
        if not filled and spec.start is None:
            needed = [
                f.name for f in spec.fields if f.required and f.kind != "checkbox"
            ]
        self.right(ctx, spec.permission, what)
        if spec.offered is not None:
            self.judged["form narrowed by person: judged against all its fields"] += 1
        if self.names(what, [f.name for f in spec.fields], needed, given, open_names):
            self.action_fields(what, spec, given)
        if isinstance(lines, dict):
            by_code = {line.model.__kind__.code: line for line in item.lines}
            for line_code, rows in lines.items():
                line = by_code.get(line_code)
                if line is None:
                    self.find("field", f"{what}: the form has no lines {line_code}")
                    continue
                action = line.kind.declared.spec.action("create")
                for row in rows if isinstance(rows, list | tuple) else [rows]:
                    row = (
                        {
                            k: v
                            for k, v in row.items()
                            if k not in ("id", "version", "remove")
                        }
                        if isinstance(row, dict)
                        else row
                    )
                    if self.names(
                        f"{line_code} (line of {code})",
                        [f.name for f in action.fields],
                        (),
                        row,
                    ):
                        self.action_fields(line_code, action, row)

    def _make(self, a: list, k: dict, open_names: bool) -> None:
        a = [*a, U, U, U, U, U]
        self._new(
            a[0],
            k.get("code", a[4]),
            k.get("given"),
            k.get("lines"),
            open_names,
            filled=True,
        )

    def _sample(self, a: list, k: dict, open_names: bool) -> None:
        item = a[1] if len(a) > 1 else U
        if not isinstance(item, self.res.Resource):
            self.cannot("a sample of a kind only known at a run")
            return
        self._new(
            a[0],
            item.model.__kind__.code,
            k.get("given"),
            None,
            open_names,
            filled=True,
        )

    def _save(self, a: list, k: dict, open_names: bool) -> None:
        ctx, item, record_id, given, lines = [*a, U, U, U, U, U][:5]
        if not isinstance(item, self.res.Resource):
            self.cannot("a save of a kind only known at a run")
            return
        code = item.model.__kind__.code
        if record_id is None:
            self._new(ctx, code, given, lines, open_names, filled=False)
        else:
            self._edit(ctx, item, given, open_names)

    def _send(self, a: list, k: dict, open_names: bool) -> None:
        ctx, item, action, record_id, given = [*a, U, U, U, U, U][:5]
        if not isinstance(item, self.res.Resource) or not isinstance(action, str):
            self.cannot("a form sent for a kind or action only known at a run")
            return
        if action == "create":
            code = item.model.__kind__.code
            self._new(ctx, code, given, None, open_names, filled=False)
        else:
            self._edit(ctx, item, given, open_names, action)

    def _edit(
        self, ctx: Any, item: Any, given: Any, open_names: bool, code: str = "change"
    ) -> None:
        what = f"{item.model.__kind__.code}.{code}"
        try:
            spec = item.kind.declared.spec.action(code)
        except KeyError:
            self.find("field", f"{what}: the page has no such form")
            return
        self.right(ctx, spec.permission, what)
        if self.names(what, [f.name for f in spec.fields], (), given, open_names):
            self.action_fields(what, spec, given)

    def _step(self, a: list, k: dict, open_names: bool) -> None:
        ctx, model, code = [*a, U, U, U][:3]
        code = k.get("code", k.get("action", code))
        if not isinstance(model, type) or not isinstance(code, str):
            self.cannot("an action or its record is only known at a run")
            return
        said = self.doctype.kind_of(model.__table__)
        values = k.get("values")
        values = {} if values is None else values
        if said is not None and any(x.code == code for x in said.lifecycle.actions):
            what = f"{said.code}.{code}"
            offered, needed = self.samples.record_action_boxes(model, code)
            typed = dict(values) if isinstance(values, dict) else values
            if isinstance(typed, dict):
                for name in ("reason", "day"):
                    if name in k and k[name] not in ("", None):
                        typed[name] = k[name]
            try:
                command = self.record_actions._wired(model, code)
                self.right(ctx, command.permission, what)
            except Exception:
                self.judged["right not judged: the command is wired at a run"] += 1
            if isinstance(ctx, Actor) and ctx.aud not in ("staff", U):
                self.judged["outsider's action on the kernel's road"] += 1
            if self.names(what, offered, needed, typed, open_names):
                action = next(x for x in said.record_actions if x.code == code)
                for name, asked in action.ask:
                    column = getattr(asked, "column", None)
                    field = None if column is None else self.doctype.field_of(column)
                    if field is not None:
                        self.choice(what, name, field.choices, typed.get(name, ""))
            return
        if said is None:
            self.find("field", f"{model.__name__} declares no actions")
            return
        self._list(ctx, said.code, code, values, open_names, k)

    def _list(
        self,
        ctx: Any,
        code: str,
        action: str,
        values: Any,
        open_names: bool,
        given: dict,
    ) -> None:
        item = self.kind(code)
        if item is not None:
            spec = item.kind.declared.spec
            self._on_spec(ctx, spec, action, values, open_names, given)

    def _on_spec(
        self,
        ctx: Any,
        spec: Any,
        action: str,
        values: Any,
        open_names: bool,
        given: dict,
    ) -> None:
        """``given``: what the press was told beside its values."""
        what = f"{spec.code}.{action}"
        try:
            said = spec.action(action)
        except KeyError:
            self.find("field", f"{what}: the page has no such button")
            return
        self.right(ctx, said.permission, what)
        if not open_names and code_missing(said, given):
            self.find("own code", f"{what}: asks the presser's own code, none given")
        offered = [f.name for f in said.fields]
        needed = [f.name for f in said.fields if f.required and f.kind != "checkbox"]
        if said.how is not None:
            rule = self.lists.KIND_RULES[said.how].reason
            if rule == "required":
                offered.append("reason")
                needed.append("reason")
            elif said.how is self.lists.ActionKind.CHANGE:
                offered.append("reason")  # a company may ask it
        if said.offered is not None:
            self.judged["form narrowed by person: judged against all its fields"] += 1
            needed = ()
        if self.names(what, offered, needed, values, open_names):
            self.action_fields(what, said, values)

    def _run_action(self, a: list, k: dict, open_names: bool) -> None:
        ctx, spec, action, _, values = [*a, U, U, U, U, U][:5]
        if isinstance(spec, Unknown) or not isinstance(action, str):
            self.cannot("a list's action or its list is only known at a run")
            return
        self._on_spec(ctx, spec, action, values, open_names, k)
        seen = a[5] if len(a) > 5 else k.get("expected_version", U)
        try:
            said = spec.action(action)
        except KeyError:
            return  # said above
        if version_missing(said, spec, seen, self.lists.KIND_RULES):
            what = f"{spec.code}.{action}"
            self.find("version", f"{what}: pressed without the version the page shows")

    def _act(self, a: list, k: dict, open_names: bool) -> None:
        a = [*a, U, U, U, U, U, U, U]
        ctx, code, action = a[0], k.get("code", a[4]), k.get("action", a[5])
        values = k.get("values")
        if not isinstance(code, str) or not isinstance(action, str):
            self.cannot("an action or its record is only known at a run")
            return
        values = {} if values is None else values
        self._list(ctx, code, action, values, open_names, k)

    def _portal(self, a: list, k: dict, open_names: bool, file: int = 0) -> None:
        a = [*a, U, U, U, U, U, U]
        ctx, code, action = a[0], a[1], a[3]
        item = self.samples.resource_named(code) if isinstance(code, str) else None
        if isinstance(code, str) and item is None:
            self.find("kind", f"no page for {code}")
        if item is None or not isinstance(action, str):
            self.cannot("a portal button only known at a run")
            return
        aud = ctx.aud if isinstance(ctx, Actor) else U
        steps = item.model.__kind__.record_actions
        step = next((s for s in steps if s.code == action), None)
        if step is None:
            self.find("field", f"{code}.{action}: no such action in the portal")
            return
        if isinstance(aud, str):
            shown = next(
                (s for s in item.model.__kind__.shown if s.audience == aud), None
            )
            if shown is None or action not in shown.actions:
                self.find("field", f"{code}.{action}: the {aud} portal has no button")
                return
        offered, needed = self.samples.record_action_boxes(item.model, action)
        asked = {*step.own_sets, *(name for name, _ in step.ask)}
        files = {
            name for name, held in step.ask if isinstance(held, self.doctype.FileAnswer)
        }
        boxes = {f"set_{n}" for n in offered & asked} | (offered & {"reason"})
        boxes |= {"shown", "_seal"}
        wanted = {f"set_{n}" for n in needed & asked} | (needed & {"reason"})
        given = dict(k)
        if file:
            given[f"set_{a[4]}"] = "the file"
        self.names(
            f"{code}.{action} in the portal",
            boxes | {f"set_{n}" for n in files},
            wanted,
            given,
            open_names,
        )

    def _portal_file(self, a: list, k: dict, open_names: bool) -> None:
        self._portal(a, k, open_names, file=1)

    def _own(self, a: list, k: dict, open_names: bool) -> None:
        self.judged["portal's own forms (create/change): not judged"] += 1

    def _own_hand(self, a: list, k: dict, open_names: bool) -> None:
        self.judged["bulk actions: not judged"] += 1

    def _page(self, a: list, k: dict, open_names: bool) -> None:
        self.judged["typed web address or a form posted as raw fields: not judged"] += 1

    # -- what only all walks together can say ------------------------------
    def set_up(self) -> None:
        """Class 7 or 8 for each write made before a walk's first press. Set-up
        only where none of its kinds is the journey's own subject and each is
        made by no page, or pressed New by a walk of another journey that is
        itself clean: built up from nothing, so two walks can't excuse each
        other."""
        inventory = json.loads((ROOT / journey_register.INVENTORY).read_text("utf-8"))
        ties: dict[str, set[str]] = {}
        for one in journey_register.scenarios(ROOT)[0]:
            ties.setdefault(one.id.partition("[")[0], set()).update(one.journeys)

        def about(case: str) -> set[str] | None:
            said = [inventory[j].get("about") for j in ties.get(case, ())]
            if not said or not all(said):
                return None  # nothing says what the journey is about
            return {k for one in said for k in one}

        def clean(case: str) -> bool:
            return not any(
                c[0] in BARS or c[0] == "w" for c in self.calls.get(case, ())
            )

        def set_up(case: str, kind: str) -> bool:
            item = self.samples.resource_of_kind(kind)
            if item is not None:
                made = item.model.__kind__.made_by
                offered = {a.code for a in item.kind.declared.spec.actions}
                if made_by_no_page(made, self.programs, offered):
                    return True
            return any(
                clean(other) and not (ties.get(other, set()) & ties.get(case, set()))
                for other in self.new_of.get(kind, ())
                if ties.get(other)
            )

        moved = True
        while moved:
            moved = False
            for case, calls in self.calls.items():
                subject = about(case)
                for at, held in enumerate(calls):
                    cls, where, said, kinds = held
                    if cls != "w" or subject is None or kinds & subject:
                        continue
                    if all(set_up(case, k) for k in kinds):
                        calls[at] = ("7", where, said, kinds)
                        moved = True
        for calls in self.calls.values():
            calls[:] = [("8", *c[1:]) if c[0] == "w" else c for c in calls]

    def reading(self) -> dict[str, Any]:
        """What the journeys page takes: each walk's classes."""
        tests = {}
        for case in sorted(self.done_cases):
            tests[case] = {
                "classes": sorted({c[0] for c in self.calls.get(case, ())}),
                "typed_rights": case in self.typed,
                "finding": case in self.found,
            }
        return {"walks": journey_register.read_hash(ROOT), "tests": tests}

    # -- all of it ---------------------------------------------------------
    def walk(self, module: Any) -> None:
        path = Path(module.__file__)
        tree = ast.parse(path.read_text("utf-8"))
        fixtures = {
            n.name: n
            for n in tree.body
            if isinstance(n, ast.FunctionDef)
            and any("fixture" in ast.unparse(d) for d in n.decorator_list)
        }
        conftests = [
            ast.parse((folder / "conftest.py").read_text("utf-8"))
            for folder in (SCENARIOS, SCENARIOS.parent)
        ]
        unread: list[str] = []
        for node, name in unmade_fixtures(tree, conftests, _source_of, unread):
            self.case = f"{path.relative_to(ROOT).as_posix()}::{node.name}"
            self.at = f"{path.name}:{node.lineno}"
            self.find("fixture", f"{name}: neither made nor imported in the file")
        for why in unread:
            self.case = path.relative_to(ROOT).as_posix()
            self.at = f"{path.name}:1"
            self.cannot(why)
        for node in tree.body:
            if not isinstance(node, ast.FunctionDef):
                continue
            if not node.name.startswith("test_"):
                continue
            for case in self.cases(node, module):
                self.done = {}
                self.case = f"{path.relative_to(ROOT).as_posix()}::{node.name}"
                self.pressed_yet = False
                for fixture in fixtures.values():
                    if any(
                        "autouse=True" in ast.unparse(d) for d in fixture.decorator_list
                    ):
                        self.follow(Func(fixture, {}, module), [], {}, 1)
                for arg in node.args.args:
                    if arg.arg in case:
                        continue
                    fixture = fixtures.get(arg.arg)
                    if arg.arg == "cast":
                        case[arg.arg] = _CastSelf
                    elif fixture is not None:
                        case[arg.arg] = self.follow(
                            Func(fixture, {}, module), [], {}, 1
                        )
                    else:
                        case[arg.arg] = U
                self.body(node.body, case, module, 0, [])
                self.done_cases.add(self.case)

    def cases(self, node: ast.FunctionDef, module: Any) -> list[dict]:
        cases: list[dict] = [{}]
        for mark in node.decorator_list:
            if not (
                isinstance(mark, ast.Call)
                and ast.unparse(mark.func) == "pytest.mark.parametrize"
            ):
                continue
            said = self.value(mark.args[0], {}, module, 0)
            rows = self.value(mark.args[1], {}, module, 0)
            if not isinstance(rows, list | tuple):
                continue
            fields = (
                [s.strip() for s in said.split(",")]
                if isinstance(said, str)
                else list(said)
            )
            grown = []
            for case in cases:
                for row in rows:
                    if isinstance(row, _Param):
                        row = row.values[0] if len(fields) == 1 else row.values
                    if len(fields) == 1:
                        row = (row,)
                    elif not isinstance(row, list | tuple):
                        row = [U] * len(fields)
                    grown.append(case | dict(zip(fields, row, strict=False)))
            cases = grown[:MANY]
        return cases


class _Cast:
    """Stands for the walk's ``cast``: its blocks say who presses."""

    def __getattr__(self, name: str) -> Any:
        def made(*a: Any, **k: Any) -> Any:  # pragma: no cover - never called
            return U

        made.__module__, made.__name__ = "cast", name
        return made


_CastSelf = _Cast()


def _declared(app: Any) -> tuple[set[tuple[str, str]], set[str]]:
    """The settings on a declared page, and the functions the program runs as
    its own work: job, task and event handlers."""
    from dotmac_kernel.modules import ModuleManifest

    settings: set[tuple[str, str]] = set()
    programs: set[str] = set()
    held = [o for o in gc.get_objects() if isinstance(o, ModuleManifest)]
    for manifest in held:
        for page in manifest.settings_pages:
            settings |= {(str(f.area), f.key) for f in page.fields}
        for job in (*manifest.jobs, *manifest.tasks, *manifest.event_handlers):
            if job.handler:
                programs.add(job.handler)
    return settings, programs


def made_by_no_page(
    made_by: tuple[str, ...], programs: set[str], actions: set[str]
) -> bool:
    """Whether no page makes a record of a kind. ``made_by`` names what makes
    one besides a form, so a kind whose list offers New is made on a page,
    whatever else makes it (D-1767)."""
    if "create" in actions or not made_by:
        return False
    return all(":" in n or n in programs for n in made_by)


def _is_browser(cls: Any) -> bool:
    return (cls.__module__, cls.__name__) == ("tests.scenarios.browser", "Browser")


def _named(said: str) -> Any:
    """``module.Class.method`` as the function it is, or None."""
    parts = said.split(".")
    for at in range(len(parts) - 1, 0, -1):
        try:
            found: Any = importlib.import_module(".".join(parts[:at]))
        except ImportError:
            continue
        for name in parts[at:]:
            found = getattr(found, name, None)
        return found if callable(found) else None
    return None


def _builtin(name: str) -> Any:
    import builtins

    return getattr(builtins, name, U)


_SAFE: set[Any] = {
    dict,
    list,
    tuple,
    set,
    frozenset,
    sorted,
    str,
    len,
    range,
    zip,
    enumerate,
    next,
    iter,
    reversed,
    int,
    bool,
}

_LOOKUPS = {
    ("tests.scenarios.journey", "kind"),
    ("dotmac_kernel.testing.samples", "resource_of_kind"),
    ("dotmac_kernel.doctype", "kind_named"),
}

#: (module, function) -> how its arguments are read.
_PRESSES = {
    ("tests.scenarios.journey", "make"): "make",
    ("tests.scenarios.journey", "act"): "act",
    ("tests.scenarios.journey", "carry_out"): "step",
    ("dotmac_kernel.record_actions", "carry_out"): "step",
    ("dotmac_kernel.list_action", "run_action"): "run_action",
    ("dotmac_kernel.doctype_resource", "save"): "save",
    ("dotmac_kernel.doctype_resource", "send"): "send",
    ("dotmac_kernel.testing.samples", "make_record"): "sample",
    ("dotmac_kernel.testing.samples", "values_for"): "sample",
    ("tests.scenarios.portal_person", "press"): "portal",
    ("tests.scenarios.portal_person", "press_with_file"): "portal_file",
    ("dotmac_kernel.doctype_resource", "create_own"): "own",
    ("dotmac_kernel.doctype_resource", "change_own"): "own",
    ("dotmac_kernel.doctype_resource", "do_own"): "own",
    ("dotmac_kernel.list_bulk", "preview_bulk"): "own_hand",
    ("dotmac_kernel.list_bulk", "run_bulk"): "own_hand",
}


def compose_app() -> None:
    """The example app composed without a database."""
    logging.disable(logging.CRITICAL)
    sys.meta_path.insert(0, _Native())
    sys.path.insert(0, str(ROOT))
    for src in sorted((ROOT / "packages").glob("*/src")):
        sys.path.insert(0, str(src))
    from dotmac_kernel.module_choice import assume_released_when_unread

    assume_released_when_unread()
    importlib.import_module("app.example.main")


def load() -> list[Any]:
    """The composed app and every walk module."""
    compose_app()
    return [
        importlib.import_module(f"tests.scenarios.{p.stem}")
        for p in sorted(SCENARIOS.glob("*.py"))
        if p.stem != "__init__"
    ]


def main(argv: list[str]) -> int:
    show = "--unread" in argv
    words = [a for a in argv if not a.startswith("--")]
    modules = load()
    reader = Reader()
    walked = 0
    for module in modules:
        name = Path(module.__file__).stem
        if not name.startswith("test_") or (
            words and not any(w in name for w in words)
        ):
            continue
        walked += 1
        started = time.monotonic()
        reader.walk(module)
        if (took := time.monotonic() - started) > 5:
            print(f"slow: {name} {took:.0f}s", file=sys.stderr, flush=True)
    reader.set_up()
    if "--write" in argv and not words:
        path = ROOT / journey_register.HONESTY
        path.write_text(
            json.dumps(reader.reading(), indent=1, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        print(f"wrote {path}")
    print(f"walk files read: {walked}")
    total = Counter(c[0] for calls in reader.calls.values() for c in set(calls))
    for cls, said in CLASSES.items():
        print(f"  class {cls}: {total[cls]} calls ({said})")
    if "--classes" in argv:
        for case in sorted(reader.calls):
            for cls, at, said, kinds in sorted(reader.calls[case], key=str):
                of = f" [{','.join(sorted(kinds))}]" if kinds else ""
                print(f"CALL\t{case}\t{cls}\t{at}\t{said}{of}")
    for what, count in sorted(reader.judged.items()):
        print(f"  {count:5d}  {what}")
    by = Counter(why.split(":")[0] if ": " in why else why for why, _ in reader.unread)
    print(f"not judged: {len(reader.unread)} places")
    for why, at in sorted(reader.unread, key=lambda x: x[1]):
        if show:
            print(f"  {at}  {why}")
    if not show:
        for why, count in by.most_common(12):
            print(f"  {count:5d}  {why}")
    if "--who" in argv:
        for line in sorted(set(reader.nobody)):
            print(f"  who: {line}")
    print(f"findings: {len(reader.findings)}")
    for what, at, said in sorted(reader.findings, key=lambda x: (x[1], x[0])):
        print(f"{what}  {at}  {said}")
    return 1 if reader.findings else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
