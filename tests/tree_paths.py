"""Tests run the source of the tree they are in.

Every package is installed editable into one shared virtualenv, so its `.pth`
files point at whichever checkout installed it. In another worktree an import,
in this process or in a child, silently read that other checkout, and a check
passed or failed on code it was not looking at.

`use_this_tree` (called by the root `conftest.py`) puts this tree's sources
first and drops every other checkout's, for this process and, through
`PYTHONPATH`, for its children. `isolated_python` does the same for a `-I`
child, which ignores `PYTHONPATH`.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def tree_sources(root: Path) -> list[str]:
    return sorted(str(source) for source in root.glob("packages/*/src"))


def _of_a_checkout(entry: str) -> bool:
    """A checkout's root, or one of its package source folders."""
    path = Path(entry)
    if path.name == "src" and path.parent.parent.name == "packages":
        return True
    return (path / "packages" / "dotmac-kernel").is_dir()


def with_tree_first(entries: list[str], root: Path) -> list[str]:
    mine = [*tree_sources(root), str(root)]
    return mine + [e for e in entries if e and not _of_a_checkout(e)]


def use_this_tree(root: Path = ROOT) -> None:
    sys.path[:] = with_tree_first(sys.path, root)
    given = os.environ.get("PYTHONPATH", "").split(os.pathsep)
    # The root itself stays out of the children's path: they start in it when
    # they need it, and the app check reads the difference.
    theirs = [e for e in given if e and not _of_a_checkout(e)]
    kept = [e for e in given if e and e == str(root)]
    os.environ["PYTHONPATH"] = os.pathsep.join([*tree_sources(root), *kept, *theirs])


def isolated_python(program: str, *args: str, root: Path = ROOT) -> list[str]:
    """The command for `python -I -c program` against `root`'s own sources."""
    preamble = (
        "import os as _o, sys as _s\n"
        "def _other(e):\n"
        "    p = e.rstrip('/').split('/')\n"
        "    return (len(p) > 3 and p[-1] == 'src' and p[-3] == 'packages') or (\n"
        "        _o.path.isdir(_o.path.join(e, 'packages', 'dotmac-kernel')))\n"
        f"_s.path[:] = {[*tree_sources(root), str(root)]!r} + [\n"
        "    e for e in _s.path if not _other(e)]\n"
        "del _o, _s, _other\n"
    )
    return [sys.executable, "-I", "-c", preamble + program, *args]
