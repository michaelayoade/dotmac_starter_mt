"""The core loads on its kernel floor, a113, and reaches for no other part.

Three proofs, none needing a database:

1. STATIC: no core file imports the screens, the reference default, any
   ``dotmac_ui`` part, or a kernel module outside the surface listed here.
2. RUNTIME: every core module imports in a fresh interpreter in which the UI
   package and the screens are unimportable.
3. SAVE: no core file commits, rolls back or opens a savepoint; the caller owns
   the save.

The allowed list is what the core actually uses and what kernel a113 has. It is
deliberately short: a new kernel part needs a decision, then a line here.
"""

from __future__ import annotations

import ast
import subprocess
import textwrap
from pathlib import Path

import dotmac_ticketing
import pytest

from tests.tree_paths import isolated_python

PACKAGE = Path(dotmac_ticketing.__file__).resolve().parent

#: Kernel modules the core may import (all present in kernel 0.1.0a113).
ALLOWED_KERNEL = frozenset(
    {
        "dotmac_kernel",
        "dotmac_kernel.audit_columns",
        "dotmac_kernel.cache",
        "dotmac_kernel.exceptions",
        "dotmac_kernel.fingerprints",
        "dotmac_kernel.idempotency",
        "dotmac_kernel.migrations.verify",
        "dotmac_kernel.models",
        "dotmac_kernel.modules",
        "dotmac_kernel.namespaces",
        "dotmac_kernel.permissions",
        "dotmac_kernel.planes",
        "dotmac_kernel.prerequisites",
        "dotmac_kernel.query",
        # The recycle bin marks tickets (tk_0015).
        "dotmac_kernel.migrations.recycle_bin",
        "dotmac_kernel.recycle_bin",
        "dotmac_kernel.transactions",
        # ``audit_words``: every module that writes audit lines names them
        # (a113, the core's floor).
        "dotmac_kernel.wording",
    }
)
#: The kernel identity tables are not the core's to read.
ALLOWED_KERNEL_MODEL_NAMES = frozenset({"Base", "Tenant", "TimestampMixin", "uuid_pk"})

#: Files that are NOT the core.
NOT_CORE = ("screens", "reference.py")


def core_files() -> list[Path]:
    out = []
    for path in sorted(PACKAGE.rglob("*.py")):
        rel = path.relative_to(PACKAGE).parts
        if rel[0] == "screens" or rel == ("reference.py",):
            continue
        out.append(path)
    return out


def _imports(path: Path) -> list[tuple[str, tuple[str, ...]]]:
    tree = ast.parse(path.read_text())
    found: list[tuple[str, tuple[str, ...]]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.extend((a.name, ()) for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            found.append((node.module, tuple(a.name for a in node.names)))
    return found


def test_the_core_is_not_empty_and_the_screens_are_outside_it() -> None:
    names = {p.name for p in core_files()}
    assert {"service.py", "actions.py", "ports.py", "models.py", "manifest.py"} <= names
    assert "lists.py" not in names and "web.py" not in names


@pytest.mark.parametrize("path", core_files(), ids=lambda p: p.name)
def test_no_core_file_imports_screens_ui_or_unlisted_kernel_parts(path: Path) -> None:
    for module, names in _imports(path):
        assert module != "dotmac_ui" and not module.startswith("dotmac_ui."), (
            f"{path.name} imports {module}: the core uses no UI part"
        )
        assert not module.startswith("dotmac_ticketing.screens"), path.name
        if module.startswith("dotmac_kernel"):
            assert module in ALLOWED_KERNEL, (
                f"{path.name} imports {module}, outside the core's kernel surface"
            )
        if module == "dotmac_kernel.models":
            assert set(names) <= ALLOWED_KERNEL_MODEL_NAMES, (
                f"{path.name} reads kernel identity tables: {names}"
            )


def test_no_core_file_names_the_kernels_identity_tables() -> None:
    forbidden = ("PartyRoleGrant", "Party", "Role", "KernelPartyType")
    for path in core_files():
        tree = ast.parse(path.read_text())
        used = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
        used |= {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
        assert not (used & set(forbidden)), (path.name, used & set(forbidden))


@pytest.mark.parametrize("path", core_files(), ids=lambda p: p.name)
def test_the_core_never_commits_rolls_back_or_opens_a_savepoint(path: Path) -> None:
    tree = ast.parse(path.read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            # Alembic migrations run in their own transaction context.
            if "migrations" in path.parts:
                continue
            assert node.func.attr not in {
                "commit",
                "rollback",
                "begin_nested",
            }, f"{path.name}:{node.lineno} calls {node.func.attr}"


def test_every_core_module_imports_where_ui_and_screens_do_not_exist() -> None:
    modules = [
        "dotmac_ticketing." + ".".join(p.relative_to(PACKAGE).with_suffix("").parts)
        for p in core_files()
        if "migrations" not in p.parts and p.name != "__init__.py"
    ]
    program = textwrap.dedent(
        f"""
        import importlib, importlib.abc, sys

        sys.path.insert(0, {str(PACKAGE.parent)!r})
        # The UI package and the screens are refused. The kernel's own package
        # loads its screen parts at a113; what a core file may name is the
        # static list above.
        class Blocker(importlib.abc.MetaPathFinder):
            def find_spec(self, name, path=None, target=None):
                top = name.split(".")[0]
                banned = (
                    top == "dotmac_ui"
                    or name.startswith("dotmac_ticketing.screens")
                )
                if banned:
                    raise ImportError("blocked: " + name)
                return None
        sys.meta_path.insert(0, Blocker())
        for name in {modules!r}:
            importlib.import_module(name)
        import dotmac_ticketing
        assert dotmac_ticketing.module.code == "ticketing"
        loaded = [m for m in sys.modules if m.startswith("dotmac_ui")]
        assert not loaded, loaded
        screens = [m for m in sys.modules if m.startswith("dotmac_ticketing.screens")]
        assert not screens, screens
        print("ok")
        """
    )
    result = subprocess.run(  # noqa: S603
        isolated_python(program),
        capture_output=True,
        text=True,
        env={"PATH": ""},
        check=False,
    )
    assert result.returncode == 0, result.stderr[-2000:]
    assert result.stdout.strip() == "ok"
