"""Every link and form of a page template leads to a page that is there.

    python scripts/template_routes.py [root]

Three things, each compared with the routes of the composed applications:

* ``surface_url("name", a=..)`` in a template and ``surface_path(request,
  "name", a=..)`` in a module: a route of that name in the module's own web
  surfaces, with exactly those path arguments (one missing or one too many is an
  error page when the page is drawn);
* the form around such a link: the route takes the form's method;
* an address written out (``href="/admin/.."``, ``action=``, ``hx-..=``, and a
  string of a module that begins with ``/admin/`` or ``/portal/``): some route
  has it, or begins with it.

A name or an address worked out while the page is drawn cannot be read here: it
is counted as not judged. The applications are loaded, no page is drawn, no
request is made and no database is asked.
"""

from __future__ import annotations

import ast
import importlib
import importlib.abc
import importlib.util
import json
import logging
import os
import re
import runpy
import subprocess
import sys
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final
from unittest.mock import MagicMock

from jinja2 import Environment, nodes

#: Every application of a tree, read there: ``app/frame/listed.py``, by its path,
#: because this script also runs outside the environment.
_composed = runpy.run_path(
    str(Path(__file__).resolve().parents[1] / "app/frame/listed.py")
)["composed"]
_FORM = re.compile(r"<form\b(?P<tag>(?:\{\{.*?\}\}|\{%.*?%\}|[^>])*)>", re.S)
_METHOD = re.compile(r"""\bmethod\s*=\s*["']?(\w+)""", re.I)
_ACTION = re.compile(r"""\baction\s*=\s*(["'])(?P<said>.*?)\1""", re.S)
_WRITTEN = re.compile(
    r"""\b(?P<kind>href|action|formaction|hx-get|hx-post|hx-put|hx-delete|src)"""
    r"""\s*=\s*(["'])(?P<said>/(?!/).*?)\2""",
    re.S,
)
_HOLE = "\0"
_MARK: Final = "template-routes: "
_STARTS: Final = ("/admin/", "/portal/")


@dataclass(frozen=True)
class Route:
    package: str
    local: str
    params: frozenset[str]
    methods: frozenset[str]
    path: str


def routes_of(app: Any) -> Iterator[Route]:
    for route in app.routes:
        path = getattr(route, "path", None)
        if path is None:
            continue
        name = getattr(route, "name", None) or ""
        parts = name.split(":")
        endpoint = getattr(route, "endpoint", None)
        yield Route(
            (getattr(endpoint, "__module__", "") or "").split(".")[0],
            parts[4] if len(parts) == 5 and parts[0] == "web" else "",
            frozenset(getattr(route, "param_convertors", {})),
            frozenset(getattr(route, "methods", None) or ("GET",)),
            path if hasattr(route, "methods") else path + "/{rest}",
        )


class _Native(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    """Compiled parts are not built here."""

    def find_spec(self, name: str, path: Any = None, target: Any = None) -> Any:
        if name.startswith("dotmac_") and name.endswith("._native"):
            return importlib.util.spec_from_loader(name, self)
        return None

    def create_module(self, spec: Any) -> Any:
        return MagicMock(__spec__=spec, __name__=spec.name, __path__=[])

    def exec_module(self, module: Any) -> None:
        pass


def _load(name: str) -> Any:
    logging.disable(logging.CRITICAL)
    sys.meta_path.insert(0, _Native())
    from dotmac_kernel.module_choice import assume_released_when_unread

    assume_released_when_unread()
    return importlib.import_module(name).app


def asked(root: Path, name: str) -> set[Route]:
    """The routes of one application, loaded in a process of its own: two
    applications in one process see each other's modules."""
    paths = [str(root), *(str(p) for p in sorted((root / "packages").glob("*/src")))]
    ran = subprocess.run(
        [sys.executable, str(Path(__file__).resolve()), "--app", name],
        cwd=root,
        env={
            "GIT_NO_LAZY_FETCH": "1",
            "HOME": os.environ.get("HOME", ""),
            "PATH": os.environ.get("PATH", ""),
            "PYTHONPATH": os.pathsep.join(paths),
            "PYTHONDONTWRITEBYTECODE": "1",
            "TRUSTED_PROXY_NETWORKS": "192.0.2.1/32",
            "DATABASE_URL": "postgresql+psycopg://x:x@localhost:1/x",
        },
        capture_output=True,
        text=True,
        check=False,
    )
    line = next((x for x in ran.stdout.splitlines() if x.startswith(_MARK)), "")
    if ran.returncode or not line:
        print(f"{name}: NOT judged, it did not load")
        print("\n".join(ran.stderr.splitlines()[-12:]))
        return set()
    return {
        Route(package, local, frozenset(params), frozenset(methods), path)
        for package, local, params, methods, path in json.loads(line[len(_MARK) :])
    }


def _package(root: Path, file: Path) -> str:
    parts = file.relative_to(root).parts
    return parts[3] if parts[0] == "packages" else parts[0]


def _called(call: nodes.Call) -> tuple[str | None, frozenset[str], bool]:
    """The name if it is written out, its arguments, and whether that is all."""
    first = call.args[0] if call.args else None
    name = first.value if isinstance(first, nodes.Const) else None
    whole = call.dyn_kwargs is None and call.dyn_args is None
    return name, frozenset(pair.key for pair in call.kwargs), whole


class Judge:
    def __init__(self, routes: set[Route]) -> None:
        self.named: dict[str, list[Route]] = defaultdict(list)
        for route in routes:
            if route.local:
                self.named[route.local].append(route)
        self.paths = sorted({(r.path, r.methods) for r in routes}, key=str)
        self.findings: set[str] = set()
        self.judged = 0
        self.unjudged = 0

    def by_name(
        self,
        where: str,
        package: str,
        name: str | None,
        given: frozenset[str],
        whole: bool,
        method: str = "",
    ) -> None:
        if name is None:
            self.unjudged += 1
            return
        self.judged += 1
        # the shared templates are drawn on every module's surface
        theirs = [
            r
            for r in self.named.get(name, [])
            if package == "dotmac_kernel" or r.package in (package, "dotmac_kernel")
        ]
        if not theirs:
            self.findings.add(f"{where}: no page '{name}' in {package}")
            return
        fits = [
            r for r in theirs if (given == r.params if whole else given <= r.params)
        ]
        if not fits:
            wanted = " or ".join(sorted({_words(r.params) for r in theirs}))
            self.findings.add(
                f"{where}: '{name}' is given {_words(given)}, takes {wanted}"
            )
        elif method and not any(self.takes(r.path, method) for r in fits):
            self.findings.add(f"{where}: '{name}' doesn't take {method}")

    def takes(self, path: str, method: str) -> bool:
        return any(p == path and method in methods for p, methods in self.paths)

    def by_address(self, where: str, said: str, method: str, begins: bool) -> None:
        """``said`` with a hole for each part worked out while drawing."""
        said = re.split(r"[?#]", said)[0]
        if said.startswith("/static/") or said.strip("/" + _HOLE) == "":
            return
        self.judged += 1
        found = [methods for path, methods in self.paths if _fits(said, path, begins)]
        shown = said.replace(_HOLE, "{..}")
        if not found:
            self.findings.add(f"{where}: no page has the address {shown}")
        elif method and not begins and not any(method in m for m in found):
            self.findings.add(f"{where}: {shown} doesn't take {method}")


def _words(names: frozenset[str]) -> str:
    return ", ".join(sorted(names)) or "nothing"


def _fits(said: str, path: str, begins: bool) -> bool:
    ours, theirs = said.strip("/").split("/"), path.strip("/").split("/")
    if _HOLE in said and any(part != _HOLE and _HOLE in part for part in ours):
        ours = ours[: next(i for i, p in enumerate(ours) if p != _HOLE and _HOLE in p)]
        begins = True
    if not begins and len(ours) != len(theirs) and ":path}" not in path:
        return False
    if len(ours) > len(theirs) and ":path}" not in path and "{rest}" not in path:
        return False
    return all(
        a == b or a == _HOLE or b.startswith("{")
        for a, b in zip(ours, theirs, strict=False)
    )


def _holes(text: str) -> str:
    return re.sub(r"\{\{.*?\}\}|\{%.*?%\}", _HOLE, text, flags=re.S)


def template(judge: Judge, root: Path, file: Path, env: Environment) -> None:
    text = file.read_text(encoding="utf-8")
    package = _package(root, file)
    where = str(file.relative_to(root))
    for call in env.parse(text).find_all(nodes.Call):
        if isinstance(call.node, nodes.Name) and call.node.name == "surface_url":
            judge.by_name(f"{where}:{call.lineno}", package, *_called(call))
    for form in _FORM.finditer(text):
        action = _ACTION.search(form["tag"])
        if action is None or "surface_url" not in action["said"]:
            continue
        said = action["said"].strip()
        if not (said.startswith("{{") and said.count("{{") == 1):
            continue
        method = _METHOD.search(form["tag"])
        line = text.count("\n", 0, form.start()) + 1
        for call in env.parse(said).find_all(nodes.Call):
            if isinstance(call.node, nodes.Name) and call.node.name == "surface_url":
                judge.by_name(
                    f"{where}:{line}",
                    package,
                    *_called(call),
                    method=method[1].upper() if method else "GET",
                )
    for found in _WRITTEN.finditer(text):
        line = text.count("\n", 0, found.start()) + 1
        kind = found["kind"]
        method = "GET" if kind in ("href", "src", "hx-get") else ""
        if kind.startswith("hx-") and kind != "hx-get":
            method = kind[3:].upper()
        judge.by_address(f"{where}:{line}", _holes(found["said"]), method, False)


def _written(node: ast.expr) -> tuple[str, bool] | None:
    """The text of a string, with holes, and whether more may follow it."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value, True
    if isinstance(node, ast.JoinedStr):
        parts = [
            part.value
            if isinstance(part, ast.Constant) and isinstance(part.value, str)
            else _HOLE
            for part in node.values
        ]
        return "".join(parts), True
    return None


def module(judge: Judge, root: Path, file: Path) -> None:
    tree = ast.parse(file.read_text(encoding="utf-8"))
    package = _package(root, file)
    where = str(file.relative_to(root))
    inside = {
        id(part)
        for node in ast.walk(tree)
        if isinstance(node, ast.JoinedStr)
        for part in ast.walk(node)
        if part is not node
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            called = node.func
            name = getattr(called, "id", getattr(called, "attr", ""))
            if name == "surface_path" and len(node.args) > 1:
                local = node.args[1]
                judge.by_name(
                    f"{where}:{node.lineno}",
                    package,
                    local.value if isinstance(local, ast.Constant) else None,
                    frozenset(k.arg for k in node.keywords if k.arg),
                    all(k.arg for k in node.keywords),
                )
        if not isinstance(node, ast.expr) or id(node) in inside:
            continue
        said = _written(node)
        if said is not None and said[0].startswith(_STARTS) and " " not in said[0]:
            judge.by_address(f"{where}:{node.lineno}", said[0], "", said[1])


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args[:1] == ["--app"]:
        said = [
            [r.package, r.local, sorted(r.params), sorted(r.methods), r.path]
            for r in routes_of(_load(args[1]))
        ]
        print(_MARK + json.dumps(said))
        return 0
    root = Path(args[0]).resolve() if args else Path(__file__).resolve().parents[1]
    routes: set[Route] = set()
    for name in _composed("main", root):
        found = asked(root, name)
        if not found:
            return 2
        routes |= found
    judge = Judge(routes)
    env = Environment(
        autoescape=True, extensions=["jinja2.ext.do", "jinja2.ext.loopcontrols"]
    )
    pages = 0
    for file in sorted((root / "packages").glob("*/src/**/*.html")):
        template(judge, root, file, env)
        pages += 1
    for file in sorted((root / "packages").glob("*/src/**/*.py")):
        if "/migrations/" not in str(file):
            module(judge, root, file)
    for finding in sorted(judge.findings):
        print(finding)
    print(
        f"template_routes: {pages} templates, {judge.judged} links judged, "
        f"{judge.unjudged} worked out while drawing, {len(judge.findings)} findings"
    )
    return 1 if judge.findings else 0


if __name__ == "__main__":
    sys.exit(main())
