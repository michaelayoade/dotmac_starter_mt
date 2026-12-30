"""Whether a script is a command its own package ships.

Four facts, all read from the source, none of them a claim the script can make
about itself (`[scripts.packaged]` in the rules file):

1. a project below the repository root declares it as an entry point;
2. a `test_*.py` file imports it and uses what it imported;
3. it knows no app: no import of an app's own code, no app's name;
4. it writes no table of another module: no SQL write to another schema or to a
   table it cannot name, and no other module's models.

Facts 3 and 4 cover the entry module and every module of the same package it
imports, so a thin entry point cannot carry the work in from next door. The
reading is static: it sees SQL text and imports, not names built at run time
other than the ones it refuses as unnameable.
"""

from __future__ import annotations

import ast
import re
import tomllib
from collections.abc import Iterator
from functools import cache
from pathlib import Path

# A write and what it writes to. `FOR UPDATE`, `ON CONFLICT DO UPDATE` and
# trigger or foreign-key clauses name no table.
_WRITE = re.compile(
    r"(?<!\bFOR )(?<!\bDO )(?<!\bON )\b"
    r"(?:INSERT\s+INTO\s+(?P<insert>\S+)"
    r"|DELETE\s+FROM\s+(?P<delete>\S+)"
    r"|TRUNCATE\s+(?:TABLE\s+)?(?P<truncate>\S+)"
    r"|UPDATE\s+(?:ONLY\s+)?(?P<update>\S+)(?=\s+(?:AS\s+\w+\s+|\w+\s+)?SET\b))",
    re.IGNORECASE,
)


def _parse(path: Path) -> ast.Module | None:
    try:
        return ast.parse(path.read_text("utf-8", "replace"))
    except (OSError, SyntaxError):
        return None


def _imports(tree: ast.Module, package: str) -> Iterator[str]:
    """Every dotted name the module imports; relative ones are made absolute."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from (a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if node.level:
                parts = package.split(".")
                base = parts[: len(parts) - node.level + 1]
                module = ".".join([*base, *([module] if module else [])])
            yield module
            yield from (f"{module}.{a.name}" for a in node.names)


def _strings(tree: ast.Module) -> Iterator[str]:
    """String constants other than docstrings; an f-string's holes are `{}`."""
    skipped: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef):
            first = node.body[0] if node.body else None
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                skipped.add(id(first.value))
        if isinstance(node, ast.JoinedStr):
            skipped.update(id(part) for part in node.values)
            yield "".join(
                part.value if isinstance(part, ast.Constant) else "{}"
                for part in node.values
            )
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and id(node) not in skipped
        ):
            yield node.value


class _Project:
    """One project's own modules, by dotted name."""

    def __init__(self, folder: Path) -> None:
        self.source = folder / "src" if (folder / "src").is_dir() else folder

    def file(self, module: str) -> Path | None:
        base = self.source.joinpath(*module.split("."))
        for path in (base.with_suffix(".py"), base / "__init__.py"):
            if path.is_file():
                return path
        return None

    def closure(self, module: str) -> Iterator[tuple[str, Path, ast.Module | None]]:
        waiting, seen = [module], set()
        while waiting:
            name = waiting.pop()
            if name in seen or (path := self.file(name)) is None:
                continue
            seen.add(name)
            tree = _parse(path)
            yield name, path, tree
            if tree is None:
                continue
            package = name if path.name == "__init__.py" else name.rpartition(".")[0]
            top = module.split(".")[0]
            waiting.extend(i for i in _imports(tree, package) if i.split(".")[0] == top)


def _knows_an_app(rule: dict, name: str, tree: ast.Module) -> str | None:
    for imported in _imports(tree, name):
        if imported.split(".")[0] in rule["app_modules"]:
            return f"{name} imports {imported}"
    names = re.compile(rule["app_names"])
    for text in _strings(tree):
        if names.search(text):
            return f"{name} names an app"
    return None


def _writes_elsewhere(top: str, name: str, tree: ast.Module) -> str | None:
    own = top.removeprefix("dotmac_")
    schemas = {"public", ""} if top == "dotmac_kernel" else {f"mod_{own}"}
    for imported in _imports(tree, name):
        parts = imported.split(".")
        if (
            parts[0].startswith("dotmac_")
            and parts[0] not in (top, "dotmac_kernel")
            and any(p == "models" or p.startswith("models_") for p in parts[1:])
        ):
            return f"{name} imports another module's models ({imported})"
    for text in _strings(tree):
        for match in _WRITE.finditer(text):
            target = next(t for t in match.groups() if t).strip("\"'();,")
            schema, dot, table = target.rpartition(".")
            if "{" in target or (schema.strip('"') if dot else "") not in schemas:
                return f"{name} writes {target}"
    return None


def _used_imports(tree: ast.Module, package: str) -> Iterator[str]:
    """The dotted names a module imports AND then uses; an import nothing reads
    does not count."""
    read = {
        node.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)
    }
    chains = {ast.unparse(n) for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                used = a.asname in read if a.asname else False
                if used or any(c.startswith(f"{a.name}.") for c in chains):
                    yield a.name
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if node.level:
                parts = package.split(".")
                base = parts[: len(parts) - node.level + 1]
                module = ".".join([*base, *([module] if module else [])])
            for a in node.names:
                if (a.asname or a.name) in read:
                    yield module
                    yield f"{module}.{a.name}"


@cache
def _tested(root: Path, skip: tuple[str, ...]) -> frozenset[str]:
    """Every dotted name some `test_*.py` file imports and uses."""
    found: set[str] = set()
    for path in root.rglob("test_*.py"):
        parts = path.relative_to(root).parts[:-1]
        if "tests" not in parts or set(parts) & (set(skip) - {"tests"}):
            continue
        if (tree := _parse(path)) is not None:
            found.update(_used_imports(tree, ".".join(parts)))
    return frozenset(found)


def commands(
    root: Path, rules: dict, projects: list[tuple[str, Path]]
) -> dict[str, str]:
    """Script path or `project#entry` -> "" when it passes, else why it does not."""
    rule = rules["scripts"]["packaged"]
    found: dict[str, str] = {}
    _tested.cache_clear()
    for name, path in projects:
        if path.name != "pyproject.toml" or "/" not in name:
            continue  # the root project is the app itself
        try:
            data = tomllib.loads(path.read_text("utf-8", "replace"))
        except tomllib.TOMLDecodeError:
            continue
        declared = {
            **data.get("tool", {}).get("poetry", {}).get("scripts", {}),
            **data.get("project", {}).get("scripts", {}),
        }
        project = _Project(path.parent)
        for entry, target in sorted(declared.items()):
            module = str(target).split(":")[0]
            file = project.file(module)
            if file is None:
                continue
            why = ""
            tested = _tested(root, tuple(rules["scripts"]["skip_dirs"]))
            if not any(t == module or t.startswith(f"{module}.") for t in tested):
                why = f"no test imports {module}"
            for loaded, _, tree in project.closure(module):
                if why:
                    break
                if tree is None:
                    why = f"{loaded} cannot be read"
                    continue
                why = (
                    _knows_an_app(rule, loaded, tree)
                    or _writes_elsewhere(module.split(".")[0], loaded, tree)
                    or ""
                )
            relative = file.relative_to(root).as_posix()
            for key in (relative, f"{name}#{entry}"):
                found[key] = why
    return found
