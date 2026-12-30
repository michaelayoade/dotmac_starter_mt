#!/usr/bin/env python3
"""A page that is declared has its title on its ``WebPage``; nothing it runs
passes one too.

``render`` refuses a second title (ADR-0006: one name per page), so such a page
always answers 500. The refusal is met only when the page is drawn in a composed
application, on that one road. Here every declared page of every package and of
``app/`` is followed from its handler through the functions it names, in its own
file and in others (a shared list, form, record, steps or versions page, an
error drawn again). ``templating.titled`` is the way for a function that also
answers a press, whose route is no page.

    python scripts/page_titles.py

What names can't show: a function reached through an object or a register. A
function that writes a title and that nothing here reaches is therefore a
finding too, never passed over. Exit 1 with findings.
"""

from __future__ import annotations

import ast
import importlib
import re
import sys
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from types import ModuleType
from typing import Final

ROOT: Final = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))

from dotmac_kernel import page_types, templating  # noqa: E402
from dotmac_kernel.modules import ModuleManifest  # noqa: E402
from dotmac_kernel.web_surfaces import (  # noqa: E402
    WebSurfaceContribution,
    surface_router_routes,
)
from fastapi.routing import APIRoute  # noqa: E402

WORD: Final = "page_title"
OURS: Final = ("dotmac_", "app.", "example_control.")

#: A function: its module and its name; a method is ``Class.method``.
Place = tuple[str, str]
Function = ast.FunctionDef | ast.AsyncFunctionDef


#: What refuses a second title, and gives one where there is none.
HOLDER: Final = templating.__name__


@dataclass
class _Read:
    """One module: its functions by name, and the methods of its classes."""

    functions: dict[str, list[Function]] = field(default_factory=dict)
    classes: dict[str, list[str]] = field(default_factory=dict)


@cache
def _read(module: str) -> _Read:
    found = _Read()
    loaded = sys.modules.get(module)
    file = getattr(loaded, "__file__", None)
    if file is None:
        return found

    def walk(node: ast.AST, owner: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, Function):
                name = f"{owner}.{child.name}" if owner else child.name
                found.functions.setdefault(name, []).append(child)
                if owner:
                    found.classes.setdefault(owner, []).append(name)
                walk(child, "")
            elif isinstance(child, ast.ClassDef):
                walk(child, child.name)
            else:
                walk(child, owner)

    walk(ast.parse(Path(file).read_text(encoding="utf-8")), "")
    return found


def _own(node: ast.AST) -> Iterator[ast.AST]:
    """Every node of a function; not those of a function written inside it,
    which counts where it is named."""
    yield node
    for child in ast.iter_child_nodes(node):
        if isinstance(child, Function):
            continue
        yield from _own(child)


def _bound(function: Function) -> set[str]:
    """The names that are the function's own values, not another function."""
    given = function.args
    names = {
        one.arg
        for one in (
            *given.posonlyargs,
            *given.args,
            *given.kwonlyargs,
            *(x for x in (given.vararg, given.kwarg) if x),
        )
    }
    return names | {
        node.id
        for node in _own(function)
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store)
    }


def _writes(node: ast.AST) -> bool:
    if isinstance(node, ast.Dict):
        return any(isinstance(k, ast.Constant) and k.value == WORD for k in node.keys)
    if isinstance(node, ast.Assign):
        return any(
            isinstance(t, ast.Subscript)
            and isinstance(t.slice, ast.Constant)
            and t.slice.value == WORD
            for t in node.targets
        )
    return isinstance(node, ast.keyword) and node.arg == WORD


def object_named(module: str, node: ast.AST) -> object:
    """What a name, or a name of another module, stands for once loaded."""
    if isinstance(node, ast.Name):
        return getattr(sys.modules.get(module), node.id, None)
    if isinstance(node, ast.Attribute):
        held = object_named(module, node.value)
        if isinstance(held, ModuleType | type):
            return getattr(held, node.attr, None)
    return None


def _places(target: object) -> Iterator[Place]:
    """Where a named function stands; of a class, each of its methods."""
    module = getattr(target, "__module__", None) or ""
    name = getattr(target, "__qualname__", "")
    if not module.startswith(OURS) or not name:
        return
    if isinstance(target, type):
        for method in _read(module).classes.get(target.__name__, ()):
            yield module, method
    elif callable(target):
        yield module, name.rpartition("<locals>.")[2]


@cache
def _registered() -> dict[Place, tuple[object, ...]]:
    """The places that ask a register which function draws the page."""
    from app.example.assembly import assembly

    return {
        ("dotmac_kernel.page_types", "_drawer"): tuple(
            draws for draws, _ in page_types._DRAWERS.values()
        ),
        ("dotmac_kernel.lists", "slot"): (assembly.list_page_handler,),
        ("dotmac_kernel.records", "slot"): (assembly.record_page_handler,),
    }


@cache
def _named(place: Place) -> tuple[Place, ...]:
    return tuple(dict.fromkeys(_following(place)))


def _following(place: Place) -> Iterator[Place]:
    module, name = place
    for draws in _registered().get(place, ()):
        yield from _places(draws)
    if module == HOLDER:
        return
    read = _read(module)
    for function in read.functions.get(name, ()):
        own = _bound(function)
        # a file read inside a function: its names are looked up there
        near: dict[str, object] = {}
        for node in _own(function):
            if isinstance(node, ast.ImportFrom) and node.module and not node.level:
                if node.module.startswith(OURS):
                    source = importlib.import_module(node.module)
                    for one in node.names:
                        near[one.asname or one.name] = getattr(source, one.name, None)
        for node in _own(function):
            if isinstance(node, ast.Name):
                if node.id in own:
                    continue
                if node.id in near:
                    yield from _places(near[node.id])
                elif node.id in read.functions:
                    yield module, node.id
                else:
                    yield from _places(object_named(module, node))
            elif isinstance(node, ast.Attribute):
                held = (
                    near.get(node.value.id)
                    if isinstance(node.value, ast.Name)
                    else None
                )
                yield from _places(
                    getattr(held, node.attr, None)
                    if held is not None
                    else object_named(module, node)
                )


@cache
def titled_places(module: str) -> frozenset[Place]:
    """The functions of a module that write a title themselves."""
    if module == HOLDER:
        return frozenset()
    return frozenset(
        (module, name)
        for name, found in _read(module).functions.items()
        for function in found
        if any(_writes(node) for node in _own(function))
    )


def reached(starts: Iterable[Place]) -> dict[Place, Place | None]:
    """Every function on the way, with the one that named it."""
    seen: dict[Place, Place | None] = dict.fromkeys(starts)
    waiting = list(seen)
    while waiting:
        place = waiting.pop()
        for following in _named(place):
            if following not in seen:
                seen[following] = place
                waiting.append(following)
    return seen


def _way(seen: dict[Place, Place | None], place: Place) -> str:
    names: list[str] = []
    at: Place | None = place
    while at is not None:
        names.append(f"{at[0]}.{at[1]}")
        at = seen[at]
    return " <- ".join(names)


@dataclass(frozen=True)
class Page:
    owner: str
    surface: str
    route: str
    handler: Callable[..., object]
    declared: bool


def pages_of(owner: str, surface: WebSurfaceContribution) -> Iterator[Page]:
    names = {page.route_name for page in surface.pages}
    for router in surface.routers:
        for route in surface_router_routes(router, owner=owner, code=surface.code):
            if isinstance(route, APIRoute):
                declared = route.name in names and "GET" in (route.methods or set())
                yield Page(owner, surface.code, route.name, route.endpoint, declared)


def module_of(file: Path) -> str:
    parts = file.relative_to(ROOT).with_suffix("").parts
    return ".".join(parts[3:] if parts[0] == "packages" else parts).removesuffix(
        ".__init__"
    )


#: A file that puts a page, or a module with pages, together.
_PUTS_TOGETHER: Final = re.compile(
    r"\b(ModuleManifest|WebSurfaceContribution)\b|surface\("
)


@cache
def every_surface() -> tuple[tuple[str, WebSurfaceContribution], ...]:
    """Of the platform, of every manifest and surface a package's files hold,
    chosen by an application or not, and of the reference application."""
    from app.example.assembly import assembly

    owners: dict[int, tuple[str, WebSurfaceContribution]] = {}

    def add(owner: str, held: object) -> None:
        if isinstance(held, WebSurfaceContribution):
            owners.setdefault(id(held), (owner, held))
        elif isinstance(held, ModuleManifest):
            for surface in held.web_surfaces:
                add(held.code, surface)

    for file in sorted(ROOT.glob("packages/*/src/**/*.py")):
        if _PUTS_TOGETHER.search(file.read_text(encoding="utf-8")):
            name = module_of(file)
            if name.startswith("dotmac_kernel.testing") or ".migrations." in name:
                continue
            for held in list(vars(importlib.import_module(name)).values()):
                add(name, held)
    for manifest in assembly.modules:
        add("", manifest)
    return tuple(owners.values())


def every_page() -> list[Page]:
    """Every route of those surfaces, and the example's own without one."""
    routes: list[Page] = []
    # the example's own pages have no surface and so declare none
    for file in sorted(ROOT.glob("app/features/*/web.py")):
        routes += [
            Page(module_of(file), "", route.name, route.endpoint, False)
            for route in importlib.import_module(module_of(file)).router.routes
            if isinstance(route, APIRoute)
        ]
    for owner, surface in every_surface():
        routes += pages_of(owner, surface)
    return list({(p.owner, p.surface, p.route, p.handler): p for p in routes}.values())


def _leading(seen: Iterable[Place]) -> set[Place]:
    """Of these, the ones from which a title is reached."""
    callers: dict[Place, list[Place]] = {}
    for place in seen:
        for following in _named(place):
            callers.setdefault(following, []).append(place)
    waiting = [one for one in seen if one in titled_places(one[0])]
    found = set(waiting)
    while waiting:
        for one in callers.get(waiting.pop(), ()):
            if one not in found:
                found.add(one)
                waiting.append(one)
    return found


def findings(pages: Sequence[Page]) -> list[str]:
    """Each declared page that also passes a title, with the way to it."""
    declared = [page for page in pages if page.declared]
    leading = _leading(reached(x for one in declared for x in _places(one.handler)))
    said = []
    for page in declared:
        if leading.isdisjoint(_places(page.handler)):
            continue
        seen = reached(_places(page.handler))
        for place in seen:
            if place in titled_places(place[0]):
                said.append(
                    f"{page.owner}.{page.surface}:{page.route}: {_way(seen, place)}"
                )
    return sorted(said)


def unreached(pages: Sequence[Page], modules: Iterable[str]) -> list[str]:
    """Writers of a title that no route here leads to."""
    pressed = [post for _, post in page_types._DRAWERS.values()]
    seen = reached(
        place
        for handler in (*(page.handler for page in pages), *pressed)
        for place in _places(handler)
    )
    return sorted(
        f"{place[0]}.{place[1]}"
        for module in modules
        for place in titled_places(module)
        if place not in seen
    )


def titling_modules() -> list[str]:
    """Every file of a package or an application that names a page title."""
    found = []
    for folder in ("packages/*/src/**/*.py", "app/**/*.py"):
        for file in sorted(ROOT.glob(folder)):
            if WORD in file.read_text(encoding="utf-8"):
                found.append(module_of(file))
                importlib.import_module(found[-1])
    return found


def main(words: Sequence[str]) -> int:
    pages = every_page()
    said = findings(pages)
    alone = unreached(pages, titling_modules())
    print(
        f"{sum(page.declared for page in pages)} declared pages of {len(pages)} "
        f"routes, {len(said)} with a second title, {len(alone)} titles nothing leads to"
    )
    for one in (*said, *(f"nothing leads to {one}" for one in alone)):
        print(one)
    return 1 if said or alone else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
