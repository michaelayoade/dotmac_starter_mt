"""A check reads the tree it runs in (`tests/tree_paths.py`)."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import dotmac_kernel

from tests.tree_paths import ROOT, isolated_python, with_tree_first

# A child that ignores PYTHONPATH must be started through `isolated_python`.
_BY_HAND = re.compile(r"sys\.executable,\s*\"-I\",\s*\"-c\"")


def _child(program: str, **options: Path) -> str:
    result = subprocess.run(  # noqa: S603
        isolated_python(program, **options),
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip()


def test_a_module_only_this_tree_has_is_found(tmp_path: Path) -> None:
    package = tmp_path / "packages" / "planted" / "src" / "planted_only_here"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("")

    found = _child(
        "import planted_only_here as p; print(p.__file__)", root=tmp_path.resolve()
    )

    assert Path(found).resolve() == (package / "__init__.py").resolve()


def test_this_process_and_its_children_import_this_tree() -> None:
    assert Path(dotmac_kernel.__file__).is_relative_to(ROOT)
    found = _child("import dotmac_kernel; print(dotmac_kernel.__file__)")
    assert Path(found).is_relative_to(ROOT)


def test_another_checkouts_sources_are_dropped(tmp_path: Path) -> None:
    other = tmp_path / "other"
    (other / "packages" / "dotmac-kernel" / "src").mkdir(parents=True)
    entries = [str(other / "packages" / "dotmac-kernel" / "src"), str(other), "/lib"]

    kept = with_tree_first(entries, ROOT)

    assert kept[-1] == "/lib" and str(ROOT) in kept
    assert not any(str(other) in entry for entry in kept)


def test_no_check_starts_an_isolated_child_by_hand() -> None:
    assert _BY_HAND.search("[sys.executable, " + '"-I", "-c", program]')
    found = [
        str(path.relative_to(ROOT))
        for folder in (ROOT / "tests", *ROOT.glob("packages/*/tests"))
        for path in folder.rglob("*.py")
        if path.name != "tree_paths.py" and _BY_HAND.search(path.read_text("utf-8"))
    ]
    assert not found, f"use tests.tree_paths.isolated_python: {found}"
