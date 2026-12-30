"""Do the rights of every job and task cover the commands it calls?

A job acts with what it declares and nothing else, so a command it reaches
without the right is refused when it runs. This reads the code: from each
handler it follows the calls it can resolve by name, also ``module.function()``
and a function handed to a ``bind_...`` port kept in a module's list,
and collects the command names handed to a command runner or looked up in a
``..._commands(...)[name]`` table, and the record steps carried out.

A command or step held in a variable or an object of its own is listed as
"can't tell" with its place. It cannot follow a call through any other port, a
listener, a hook or a method on a value, so no finding means nothing was seen,
not that nothing is there.

    python scripts/job_rights.py            # all three apps
"""

from __future__ import annotations

import ast
import importlib
import pathlib
import runpy
import sys
from collections.abc import Iterable
from typing import Any

#: Functions that run the command named in one of their arguments.
RUNNERS = {"run_billing", "_funded_billing", "_billing", "_run_billing"}
#: Every application of a tree, read there: ``app/frame/listed.py``, by its path,
#: because this script also runs outside the environment.
_composed = runpy.run_path(
    str(pathlib.Path(__file__).resolve().parents[1] / "app/frame/listed.py")
)["composed"]
APPS = _composed("assembly")


class Source:
    def __init__(self, roots: Iterable[pathlib.Path]) -> None:
        self.functions: dict[tuple[str, str], ast.AST] = {}
        self.names: dict[str, dict[str, tuple[str, str]]] = {}
        self.strings: dict[str, dict[str, str]] = {}
        #: binder -> the list it fills; then what was handed to it
        self.binders: dict[tuple[str, str], tuple[str, str]] = {}
        self.handed: list[tuple[str, str, str]] = []
        self.bound: dict[tuple[str, str], list[tuple[str, str]]] = {}
        self.files: dict[str, str] = {}
        #: places the last ``reached`` could not read
        self.unread: set[str] = set()
        for root in roots:
            for path in root.rglob("*.py"):
                if "migrations" not in path.parts:
                    self._read(root, path)
        for module, binder, name in self.handed:
            port = self.binders.get(self.origin(module, binder))
            found = self.resolve(module, name)
            if port is not None and found is not None:
                self.bound.setdefault(port, []).append(found)

    def origin(self, module: str, name: str) -> tuple[str, str]:
        for _ in range(5):
            found = self.names.get(module, {}).get(name)
            if found is None or found == (module, name):
                break
            module, name = found
        return module, name

    def _read(self, root: pathlib.Path, path: pathlib.Path) -> None:
        parts = path.relative_to(root).with_suffix("").parts
        module = ".".join(parts[:-1] if parts[-1] == "__init__" else parts)
        tree = ast.parse(path.read_text())
        self.files[module] = str(path.relative_to(root))
        names = self.names.setdefault(module, {})
        strings = self.strings.setdefault(module, {})
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                for alias in node.names:
                    names[alias.asname or alias.name] = (node.module, alias.name)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.asname and "." in alias.name:
                        package, _, last = alias.name.rpartition(".")
                        names[alias.asname] = (package, last)
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id.startswith("bind_")
            ):
                self.handed.extend(
                    (module, node.func.id, arg.id)
                    for arg in node.args
                    if isinstance(arg, ast.Name)
                )
        for node in tree.body:
            if isinstance(node, ast.FunctionDef) and node.name.startswith("bind_"):
                for inner in ast.walk(node):
                    if (
                        isinstance(inner, ast.Subscript)
                        and isinstance(inner.ctx, ast.Store)
                        and isinstance(inner.value, ast.Name)
                    ):
                        self.binders[module, node.name] = (module, inner.value.id)
            if isinstance(node, ast.FunctionDef):
                self.functions[module, node.name] = node
                names[node.name] = (module, node.name)
            elif isinstance(node, ast.ClassDef):
                for item in node.body:
                    if isinstance(item, ast.FunctionDef):
                        self.functions[module, f"{node.name}.{item.name}"] = item
            elif isinstance(node, ast.Assign | ast.AnnAssign):
                targets = (
                    node.targets if isinstance(node, ast.Assign) else [node.target]
                )
                value = node.value
                if isinstance(value, ast.Constant) and isinstance(value.value, str):
                    for target in targets:
                        if isinstance(target, ast.Name):
                            strings[target.id] = value.value

    def resolve(self, module: str, name: str) -> tuple[str, str] | None:
        for _ in range(5):  # through re-exports
            if (module, name) in self.functions:
                return module, name
            found = self.names.get(module, {}).get(name)
            if found is None or found == (module, name):
                return None
            module, name = found
        return None

    def said(self, module: str, node: ast.AST) -> str | None:
        """The string a literal or a module constant stands for."""
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        if not isinstance(node, ast.Name):
            return None
        name = node.id
        for _ in range(5):
            if name in self.strings.get(module, {}):
                return self.strings[module][name]
            found = self.names.get(module, {}).get(name)
            if found is None:
                return None
            module, name = found
        return None

    def attribute(self, module: str, node: ast.Attribute) -> tuple[str, str] | None:
        """``module.function`` where ``module`` was imported by name."""
        if not isinstance(node.value, ast.Name):
            return None
        found = self.names.get(module, {}).get(node.value.id)
        if found is None or ".".join(found) not in self.names:
            return None
        return self.resolve(".".join(found), node.attr)

    def reached(
        self, module: str, name: str
    ) -> tuple[set[str], set[tuple[str, str, str]]]:
        """(command names, (where, model, step)) reachable from one handler."""
        commands: set[str] = set()
        steps: set[tuple[str, str, str]] = set()
        self.unread = set()
        first = self.resolve(module, name)
        waiting = [] if first is None else [first]
        seen: set[tuple[str, str]] = set(waiting)
        while waiting:
            here = waiting.pop()
            for node in ast.walk(self.functions[here]):
                found = (
                    self.resolve(here[0], node.id)
                    if isinstance(node, ast.Name)
                    else self.attribute(here[0], node)
                    if isinstance(node, ast.Attribute)
                    else None
                )
                if found is not None and found not in seen:
                    seen.add(found)
                    waiting.append(found)
                if isinstance(node, ast.Name):
                    for port in self.bound.get(self.origin(here[0], node.id), []):
                        if port not in seen:
                            seen.add(port)
                            waiting.append(port)
                # a runner's own body names what its callers give it
                inside_runner = here[1] in RUNNERS
                if _from_table(node):
                    if said := self.said(here[0], node.slice):
                        commands.add(said)
                    elif not inside_runner:
                        self._cannot(here[0], node)
                if not isinstance(node, ast.Call):
                    continue
                called = node.func
                label = (
                    called.id
                    if isinstance(called, ast.Name)
                    else called.attr
                    if isinstance(called, ast.Attribute)
                    else ""
                )
                if label in RUNNERS:
                    named = [
                        said
                        for arg in node.args
                        if (said := self.said(here[0], arg)) and said.count(".") >= 1
                    ]
                    commands.update(named)
                    if not named and not inside_runner:
                        self._cannot(here[0], node)
                if (
                    label == "run_command"
                    and not inside_runner
                    and not (len(node.args) > 1 and _from_table(node.args[1]))
                ):
                    self._cannot(here[0], node)
                if label == "carry_out":
                    model = node.args[1] if len(node.args) > 2 else None
                    step = (
                        self.said(here[0], node.args[2]) if len(node.args) > 2 else None
                    )
                    if isinstance(model, ast.Name) and step:
                        steps.add((here[0], model.id, step))
                    else:
                        self._cannot(here[0], node)
        return commands, steps

    def _cannot(self, module: str, node: ast.AST) -> None:
        # the kernel's own runner: what it is given is read where it is called
        if module in ("dotmac_kernel.commands", "dotmac_kernel.record_actions"):
            return
        self.unread.add(f"{self.files[module]}:{getattr(node, 'lineno', 0)}")


def _from_table(node: ast.AST) -> bool:
    """``..._commands(...)[name]``"""
    return (
        isinstance(node, ast.Subscript)
        and isinstance(node.value, ast.Call)
        and isinstance(node.value.func, ast.Name)
        and node.value.func.id.endswith("_commands")
    )


def read(modules: Iterable[Any], root: pathlib.Path) -> tuple[list[str], list[str]]:
    """(findings, places that can't be told) over every job and task."""
    from dotmac_kernel.record_actions import _declared

    source = Source([*sorted((root / "packages").glob("*/src")), root])
    found, unread = [], set()
    for module in modules:
        for job in (*getattr(module, "jobs", ()), *getattr(module, "tasks", ())):
            where, name = job.handler.split(":")
            own = f"{module.code}.{job.code}"
            if source.resolve(where, name) is None:
                found.append(f"{own}: its handler can't be read")
                continue
            commands, steps = source.reached(where, name)
            unread.update(f"{own}: can't tell at {place}" for place in source.unread)
            needed = set(commands)
            for at, model_name, step in steps:
                home, its_name = source.origin(at, model_name)
                model = getattr(sys.modules.get(home), its_name, None)
                if model is None:
                    found.append(f"{own}: record {model_name} of {at} can't be read")
                    continue
                needed.update(
                    action.right
                    for action in _declared(model).record_actions
                    if action.code == step
                )
            if missing := sorted(needed - set(job.permissions)):
                found.append(f"{own}: {', '.join(missing)}")
    return sorted(found), sorted(unread)


def findings(modules: Iterable[Any], root: pathlib.Path) -> list[str]:
    return read(modules, root)[0]


if __name__ == "__main__":
    wrong = False
    for app in APPS:
        modules = importlib.import_module(app).assembly.modules
        said, unread = read(modules, pathlib.Path.cwd())
        print(f"== {app}")
        print("\n".join(said) or "no job reaches a command without its right")
        print("\n".join(unread))
        wrong = wrong or bool(said)
    sys.exit(1 if wrong else 0)
