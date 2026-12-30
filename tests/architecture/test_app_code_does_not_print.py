"""App and package code logs; it does not print, and it attaches no handler by
assigning a logger's list.

`print` goes round the redactor, and so does `logger.handlers.append(...)`. The
prints that exist are counted per file. The counts may only go down.

A command its own package declares and tests prints its answer: the app check's
`package-command` rule (`dotmac_app_check.packaged`) decides which files those
are. Such a file is not listed here, unless other source code imports it: then
it is a library too, and its prints are counted like any other.
"""

from __future__ import annotations

import ast
import json
import sys
import tomllib
from collections.abc import Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools/app_check"))

from dotmac_app_check import packaged  # noqa: E402

BASELINE = Path(__file__).with_name("print_baseline.json")
#: The set-up itself manages the handler lists.
_OWNER = "packages/dotmac-kernel/src/dotmac_kernel/monitoring/logs.py"
_CHANGES = {"append", "extend", "insert"}


def _sources() -> Iterator[tuple[str, ast.Module]]:
    for top in (ROOT / "packages", ROOT / "app"):
        for path in top.rglob("*.py"):
            if "tests" in path.parts or "node_modules" in path.parts:
                continue
            yield (
                path.relative_to(ROOT).as_posix(),
                ast.parse(path.read_text(encoding="utf-8")),
            )


def count_prints(tree: ast.AST) -> int:
    return sum(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "print"
        for node in ast.walk(tree)
    )


def _is_handlers(node: ast.AST) -> bool:
    return isinstance(node, ast.Attribute) and node.attr == "handlers"


def _logger_like(node: ast.expr) -> bool:
    text = ast.unparse(node).lower()
    return "log" in text or text == "root"


def handler_list_changes(tree: ast.AST) -> list[int]:
    found = []
    for node in ast.walk(tree):
        targets: list[ast.expr] = []
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AugAssign | ast.AnnAssign):
            targets = [node.target]
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in _CHANGES
        ):
            targets = [node.func.value]
        for target in targets:
            if isinstance(target, ast.Subscript):
                target = target.value
            if _is_handlers(target) and _logger_like(target.value):  # type: ignore[attr-defined]
                found.append(node.lineno)
    return found


def test_the_rules_see_what_they_are_for() -> None:
    assert count_prints(ast.parse("print(a)\nfoo.print(b)")) == 1
    for line in (
        "logger.handlers = [h]",
        "logging.getLogger().handlers.append(h)",
        "root.handlers += [h]",
        "log.handlers[0] = h",
    ):
        assert handler_list_changes(ast.parse(line)), line
    assert not handler_list_changes(ast.parse("registry.handlers.append(h)"))


def package_commands(root: Path) -> set[str]:
    """Files that pass the app check's `package-command` rule."""
    rules = tomllib.loads(
        (ROOT / "tools/app_check/dotmac_app_check/rules.toml").read_text("utf-8")
    )
    projects = [
        (path.relative_to(root).as_posix(), path)
        for path in root.glob("packages/*/pyproject.toml")
    ]
    found = packaged.commands(root, rules, projects)
    commands = {name for name, why in found.items() if not why and "#" not in name}
    return commands - imported_by_source(root, commands)


def _module_of(path: Path, root: Path) -> str:
    parts = path.relative_to(root).with_suffix("").parts
    if "src" in parts:
        parts = parts[parts.index("src") + 1 :]
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def imported_by_source(root: Path, files: set[str]) -> set[str]:
    """Those of `files` that a source module imports. A package's `__main__`
    only runs its command, so it is not counted."""
    modules = {_module_of(root / name, root): name for name in files}
    found: set[str] = set()
    for top in (root / "packages", root / "app"):
        for path in top.rglob("*.py"):
            if "tests" in path.parts or path.name == "__main__.py":
                continue
            own = _module_of(path, root)
            package = own if path.name == "__init__.py" else own.rpartition(".")[0]
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for name in packaged._imports(tree, package):
                if name in modules and name != own:
                    found.add(modules[name])
    return found


def test_only_a_declared_tested_command_may_print(tmp_path: Path) -> None:
    package = tmp_path / "packages/dotmac-planted"
    source = package / "src/dotmac_planted"
    source.mkdir(parents=True)
    for name in ("__init__", "command", "library"):
        (source / f"{name}.py").write_text("def main():\n    print(1)\n")
    (package / "pyproject.toml").write_text(
        '[tool.poetry.scripts]\nplanted = "dotmac_planted.command:main"\n'
    )
    command = "packages/dotmac-planted/src/dotmac_planted/command.py"
    assert package_commands(tmp_path) == set()  # no test imports it yet
    (tmp_path / "tests").mkdir()
    test = tmp_path / "tests/test_it.py"
    test.write_text("if False:\n    import dotmac_planted.command\n")
    assert package_commands(tmp_path) == set()  # imported and never used
    test.write_text("from dotmac_planted.command import main\nmain()\n")
    assert package_commands(tmp_path) == {command}
    (source / "library.py").write_text("from .command import main\nprint(main)\n")
    assert package_commands(tmp_path) == set()  # now it is library code too


def test_prints_only_shrink() -> None:
    commands = package_commands(ROOT)
    counts = {
        name: n
        for name, tree in _sources()
        if name not in commands and (n := count_prints(tree))
    }
    assert counts == json.loads(
        BASELINE.read_text()
    ), f"log instead of printing; if a count went down, lower it in {BASELINE.name}"


def test_no_handler_list_is_written_to() -> None:
    found = {
        name: lines
        for name, tree in _sources()
        if name != _OWNER and (lines := handler_list_changes(tree))
    }
    assert not found, f"use addHandler(closed_handler(...)): {found}"
