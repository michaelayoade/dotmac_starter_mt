"""An upper module works with the EARLIEST lower version it claims.

For each requirement of one Starter module on another, the lower package is read
as it was at the floor (its release tag, or the tree when the floor is the
version not yet released) and every name the upper imports, and every keyword it
passes to an imported function, must exist there. This proves the call surface,
not behaviour. Needs release tags, and fails without them.
"""

from __future__ import annotations

import ast
import re
import subprocess
import tomllib
from collections.abc import Callable, Mapping
from functools import cache
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
FOUNDATIONS = {"dotmac-kernel", "dotmac-ui"}
_FLOOR = re.compile(r">=\s*([0-9a-z.]+)")

# Floors naming a version that was never released: nothing can prove them. An
# entry fails once its floor becomes readable.
NEVER_PUBLISHED = {
    ("dotmac-runner-transport-github-actions", "dotmac-runner-transport"),
}

Reader = Callable[[str], "str | None"]


def _version(distribution: str) -> str:
    text = (ROOT / "packages" / distribution / "pyproject.toml").read_text("utf-8")
    return tomllib.loads(text)["tool"]["poetry"]["version"]


def _reader(distribution: str, floor: str) -> Reader | None:
    """Read a lower package's source files as they were at ``floor``."""
    import_name = distribution.replace("-", "_")
    base = f"packages/{distribution}/src/{import_name}"
    tag = f"{distribution}-v{floor}"
    tagged = subprocess.run(  # noqa: S603
        ["git", "rev-parse", "--verify", "--quiet", f"refs/tags/{tag}"],  # noqa: S607
        cwd=ROOT,
        capture_output=True,
        check=False,
    )

    def from_tag(name: str) -> str | None:
        shown = subprocess.run(  # noqa: S603
            ["git", "show", f"{tag}:{base}/{name}"],  # noqa: S607
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        return shown.stdout if shown.returncode == 0 else None

    def from_tree(name: str) -> str | None:
        path = ROOT / base / name
        return path.read_text("utf-8") if path.is_file() else None

    if tagged.returncode == 0:
        return from_tag
    return from_tree if floor == _version(distribution) else None


def _public(init: ast.Module) -> set[str]:
    for node in init.body:
        if isinstance(node, ast.Assign) and any(
            getattr(target, "id", None) == "__all__" for target in node.targets
        ):
            return set(ast.literal_eval(node.value))
    return set()


def _keywords(read: Reader, lower: str, init: ast.Module, name: str) -> set[str] | None:
    """Keywords the function accepts at the floor; None if it is not checkable."""
    for node in init.body:
        if isinstance(node, ast.ImportFrom) and node.module:
            if any((a.asname or a.name) == name for a in node.names):
                source = read(node.module.removeprefix(f"{lower}.") + ".py")
                if source is None or not node.module.startswith(f"{lower}."):
                    return None
                for item in ast.parse(source).body:
                    # An ``@overload`` stub is not the signature that runs.
                    if (
                        isinstance(item, ast.FunctionDef)
                        and item.name == name
                        and not any(
                            getattr(d, "id", getattr(d, "attr", "")) == "overload"
                            for d in item.decorator_list
                        )
                    ):
                        if item.args.kwarg:
                            return None
                        args = [*item.args.args, *item.args.kwonlyargs]
                        return {a.arg for a in args}
    return None


def floor_violations(lower: str, read: Reader, sources: Mapping[str, str]) -> list[str]:
    init_source = read("__init__.py")
    assert init_source is not None, f"{lower} has no package at this floor"
    init = ast.parse(init_source)
    public = _public(init)
    found: list[str] = []
    for where, source in sources.items():
        tree = ast.parse(source)
        imported: dict[str, str] = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == lower:
                for alias in node.names:
                    imported[alias.asname or alias.name] = alias.name
                    if alias.name not in public:
                        found.append(f"{where}: {lower} has no {alias.name}")
        for node in ast.walk(tree):
            if not (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id in imported
            ):
                continue
            name = imported[node.func.id]
            accepted = _keywords(read, lower, init, name)
            if accepted is None:
                continue
            for keyword in node.keywords:
                if keyword.arg and keyword.arg not in accepted:
                    found.append(f"{where}: {name} takes no {keyword.arg}")
    return found


@cache
def _edges() -> tuple[tuple[str, str, str], ...]:
    """(upper distribution, lower distribution, requirement)."""
    edges = []
    for pyproject in sorted(ROOT.glob("packages/*/pyproject.toml")):
        data = tomllib.loads(pyproject.read_text("utf-8"))
        poetry = data.get("tool", {}).get("poetry", {}).get("dependencies", {})
        for name, requirement in poetry.items():
            if name.startswith("dotmac-") and name not in FOUNDATIONS:
                edges.append((pyproject.parent.name, name, requirement))
    return tuple(edges)


def _sources(distribution: str) -> dict[str, str]:
    root = ROOT / "packages" / distribution / "src"
    return {
        str(path.relative_to(root)): path.read_text("utf-8")
        for path in sorted(root.rglob("*.py"))
    }


def test_there_are_edges_to_check() -> None:
    uppers = {upper for upper, _, _ in _edges()}
    assert {"dotmac-expenses", "dotmac-money-flows"} <= uppers


@pytest.mark.parametrize(
    ("upper", "lower", "requirement"),
    _edges(),
    ids=[f"{u}->{low}" for u, low, _ in _edges()],
)
def test_the_earliest_claimed_lower_version_offers_what_is_used(
    upper: str, lower: str, requirement: str
) -> None:
    floor = _FLOOR.match(requirement) if isinstance(requirement, str) else None
    assert floor, f"{upper} requires {lower} {requirement!r}: no readable floor"
    read = _reader(lower, floor[1])
    if (upper, lower) in NEVER_PUBLISHED:
        assert read is None, f"{lower} {floor[1]} is now provable; remove the entry"
        return
    assert read is not None, f"{lower} {floor[1]} is neither tagged nor in the tree"
    assert floor_violations(lower.replace("-", "_"), read, _sources(upper)) == []


@pytest.mark.parametrize(
    ("floor", "needle"),
    [("0.1.0a7", "has no attach_file"), ("0.1.0a7", "has no require_uploader")],
)
def test_a_floor_set_too_low_is_refused(floor: str, needle: str) -> None:
    read = _reader("dotmac-files", floor)
    assert read is not None, "the dotmac-files release tags are required"
    violations = floor_violations("dotmac_files", read, _sources("dotmac-expenses"))
    assert any(needle in item for item in violations), violations


def test_a_keyword_the_floor_does_not_take_is_refused() -> None:
    read = _reader("dotmac-files", "0.1.0a7")
    assert read is not None
    planted = {
        "p.py": "from dotmac_files import request_deletion\n"
        "request_deletion(db, scope=s, file_id=i, now=n, force=True)\n"
    }
    assert floor_violations("dotmac_files", read, planted) == [
        "p.py: request_deletion takes no force"
    ]


def test_a_floor_that_was_never_published_is_refused() -> None:
    assert _reader("dotmac-files", "0.1.0a99") is None
