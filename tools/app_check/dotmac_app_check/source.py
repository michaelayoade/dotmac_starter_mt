"""The app as files. Nothing here imports or runs the app."""

from __future__ import annotations

import ast
import re
import subprocess
import tarfile
import tempfile
import tomllib
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path


class CheckFailed(Exception):
    """The check could not run. Never read as "no differences"."""


@dataclass(frozen=True)
class Module:
    path: str
    text: str
    tree: ast.Module | None

    @property
    def lines(self) -> int:
        return len(self.text.splitlines())

    @cached_property
    def imports(self) -> frozenset[str]:
        found: set[str] = set()
        for node in ast.walk(self.tree) if self.tree else ():
            if isinstance(node, ast.Import):
                found.update(a.name for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                found.add(node.module)
                found.update(f"{node.module}.{a.name}" for a in node.names)
        return frozenset(found)


class App:
    def __init__(self, root: Path, rules: dict) -> None:
        self.root = root
        #: What a check has already worked out about this app.
        self.cache: dict[str, object] = {}
        skip = set(rules["skip_dirs"])
        self.python = [
            _module(root, path)
            for path in _files(root, rules["source_roots"], "*.py", skip)
        ]
        if not self.python:
            raise CheckFailed(f"no Python source under {rules['source_roots']}")
        self.templates = [
            (path.relative_to(root).as_posix(), path.read_text("utf-8", "replace"))
            for path in _files(root, rules["template_roots"], "*.html", skip)
        ]
        self.imports = frozenset().union(*(m.imports for m in self.python))

    def read(self, name: str) -> str:
        path = self.root / name
        return path.read_text("utf-8", "replace") if path.is_file() else ""

    def _toml(self, name: str) -> dict:
        text = self.read(name)
        try:
            return tomllib.loads(text) if text else {}
        except tomllib.TOMLDecodeError as error:
            raise CheckFailed(f"{name} is not readable: {error}") from error

    @cached_property
    def locked(self) -> dict[str, str]:
        """Name to version, from the lock file."""
        for name in ("poetry.lock", "uv.lock"):
            packages = self._toml(name).get("package")
            if packages:
                return {p["name"].lower(): p.get("version", "") for p in packages}
        raise CheckFailed("no poetry.lock or uv.lock: versions cannot be read")

    @cached_property
    def locked_entries(self) -> list[tuple[str, str, frozenset[str]]]:
        """Every entry of the lock file: name, version and the files' hashes. A
        name may stand more than once, one entry per platform."""
        entries = []
        for name in ("poetry.lock", "uv.lock"):
            for p in self._toml(name).get("package", []):
                files = [*p.get("files", []), *p.get("wheels", [])]
                files += [p["sdist"]] if "sdist" in p else []
                hashes = frozenset(
                    f["hash"].removeprefix("sha256:").lower()
                    for f in files
                    if "hash" in f
                )
                entries.append((p["name"].lower(), p.get("version", ""), hashes))
            if entries:
                return entries
        return entries

    @cached_property
    def direct(self) -> frozenset[str]:
        """Names the app itself declares it needs."""
        project = self._toml("pyproject.toml")
        poetry = project.get("tool", {}).get("poetry", {})
        names = set(poetry.get("dependencies", {}))
        for entry in project.get("project", {}).get("dependencies", []):
            names.add(re.split(r"[\s\[<>=!~;(@]", entry, maxsplit=1)[0])
        return frozenset(n.lower() for n in names)


def _files(root: Path, roots: list[str], pattern: str, skip: set[str]) -> list[Path]:
    found: set[Path] = set()
    for name in roots:
        for path in (root / name).rglob(pattern):
            parts = set(path.relative_to(root).parts[:-1])
            if path.is_file() and not path.is_symlink() and not parts & skip:
                found.add(path)
    return sorted(found)


def _module(root: Path, path: Path) -> Module:
    text = path.read_text("utf-8", "replace")
    try:
        tree = ast.parse(text)
    except SyntaxError:
        tree = None
    return Module(path.relative_to(root).as_posix(), text, tree)


@contextmanager
def checkout(root: Path, ref: str | None) -> Iterator[Path]:
    """The directory to read: as it is, or one commit of it in a scratch copy."""
    if not root.is_dir():
        raise CheckFailed(f"no directory {root}")
    if ref is None:
        yield root
        return
    with tempfile.TemporaryDirectory() as scratch:
        archive = Path(scratch) / "tree.tar"
        done = subprocess.run(  # noqa: S603 - fixed program, no shell
            ["git", "-C", str(root), "archive", "-o", str(archive), "--", ref],  # noqa: S607
            capture_output=True,
            text=True,
        )
        if done.returncode:
            raise CheckFailed(f"cannot read {ref!r}: {done.stderr.strip()}")
        target = Path(scratch) / "tree"
        with tarfile.open(archive) as handle:
            # Links are left out: nothing outside the commit is read.
            members = [m for m in handle.getmembers() if m.isfile() or m.isdir()]
            handle.extractall(target, members=members, filter="data")
        yield target
