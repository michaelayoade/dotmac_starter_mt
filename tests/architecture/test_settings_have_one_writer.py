"""One way to write a setting or a word: through `dotmac_settings_admin.service`.

Every road (page, Words, API, import, approval, restore, clear) ends in
`service._apply` / the service's own clear, which take the page lock first, then
the pending lock, check the person's right at that moment, refuse read-only and
command-owned keys, write and audit. A second writer would skip some of that
(three times a road did), so the rule is structural, not a list of names:

* A. nothing outside the kernel, the service and two named accounting files may
  name a raw writer (``upsert_by_key``, ``clear_by_key``, ``ensure_by_key``,
  the wording ``save_*`` writers), however it was imported or aliased;
* B. nothing outside them may construct the setting rows or hand a setting model
  to an ORM write (``add``, ``delete``, ``insert``, ``update``, ``merge`` ...);
* C. nothing outside them (and the migrations) may name the tables in code: a
  string with a table name is raw SQL.

Each rule has a planted bad example that must be caught.
"""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WRITERS = frozenset(
    {
        "upsert_by_key",
        "clear_by_key",
        "ensure_by_key",
        "save_words",
        "save_values",
        "save_columns",
        "save_personal_columns",
    }
)
MODELS = frozenset({"DomainSetting", "DomainSettingHistory"})
TABLES = ("domain_settings", "domain_setting_history")
ORM_WRITES = frozenset(
    {"add", "add_all", "delete", "merge", "insert", "update", "bulk_save_objects"}
)
#: Files that may write: the kernel (it owns the writers), the one service, and
#: the accounting module's two command files for its own governed settings.
ALLOWED = (
    "packages/dotmac-kernel/",
    "packages/dotmac-settings-admin/src/dotmac_settings_admin/service.py",
    # A person's own column choice (the personal domain): one person's preference,
    # never a tenant setting, so no page lock or approval applies.
    "packages/dotmac-staff-workspace/src/dotmac_staff_workspace/list_ops.py",
    # Start-up seeding of platform (no-tenant) default rows: never a tenant write.
    "packages/dotmac-settings-admin/src/dotmac_settings_admin/seed.py",
    "packages/dotmac-accounting/src/dotmac_accounting/posting_config.py",
)


def _docstring_nodes(tree: ast.AST) -> set[int]:
    found: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef):
            body = getattr(node, "body", [])
            if (
                body
                and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant)
            ):
                found.add(id(body[0].value))
    return found


def violations(files: list[Path], root: Path) -> list[str]:
    found: list[str] = []
    for path in files:
        rel = path.relative_to(root).as_posix()
        if rel.startswith(ALLOWED) or rel.startswith("tests/") or "/tests/" in rel:
            continue
        if "/migrations/" in rel:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        docs = _docstring_nodes(tree)
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom | ast.Import):
                for alias in node.names:
                    base = alias.name.rsplit(".", 1)[-1]
                    if base in WRITERS:
                        found.append(f"A {rel}:{node.lineno} imports {base}")
            elif isinstance(node, ast.Name):
                if node.id in WRITERS:
                    found.append(f"A {rel}:{node.lineno} names {node.id}")
            elif isinstance(node, ast.Attribute):
                if node.attr in WRITERS:
                    found.append(f"A {rel}:{node.lineno} names {node.attr}")
            if isinstance(node, ast.Call):
                fn = node.func
                name = fn.id if isinstance(fn, ast.Name) else getattr(fn, "attr", "")
                if name in MODELS:
                    found.append(f"B {rel}:{node.lineno} builds {name}")
                if name in ORM_WRITES and any(
                    (isinstance(n, ast.Name) and n.id in MODELS)
                    or (isinstance(n, ast.Attribute) and n.attr in MODELS)
                    for arg in (*node.args, *(k.value for k in node.keywords))
                    for n in ast.walk(arg)
                ):
                    found.append(f"B {rel}:{node.lineno} {name} on a setting model")
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and id(node) not in docs
                and any(t in node.value for t in TABLES)
            ):
                found.append(f"C {rel}:{node.lineno} names a table")
    return found


def _sources(root: Path) -> list[Path]:
    return [
        p
        for top in ("app", "packages")
        for p in (root / top).rglob("*.py")
        if "node_modules" not in p.parts
    ]


def test_only_the_settings_service_writes_settings_and_words() -> None:
    assert violations(_sources(ROOT), ROOT) == []


def _plant(tmp_path: Path, body: str) -> list[str]:
    bad = tmp_path / "packages" / "dotmac-somewhere" / "src" / "bad.py"
    bad.parent.mkdir(parents=True, exist_ok=True)
    bad.write_text(body)
    return violations([bad], tmp_path)


def test_an_aliased_writer_is_caught(tmp_path: Path) -> None:
    got = _plant(
        tmp_path,
        "from dotmac_kernel.settings_resolver import upsert_by_key as quiet\n"
        "def go(db):\n    quiet(db, 'display', 'timezone', 'x')\n",
    )
    assert any(v.startswith("A ") and "upsert_by_key" in v for v in got)
    module_alias = _plant(
        tmp_path,
        "import dotmac_kernel.settings_resolver as sr\n"
        "def go(db):\n    sr.clear_by_key(db, 'display', 'timezone')\n",
    )
    assert any("clear_by_key" in v for v in module_alias)


def test_ensure_by_key_is_caught(tmp_path: Path) -> None:
    got = _plant(
        tmp_path,
        "def go(db, r):\n    r.ensure_by_key(db, 'display', 'timezone', 'x')\n",
    )
    assert any("ensure_by_key" in v for v in got)


def test_an_orm_write_is_caught(tmp_path: Path) -> None:
    got = _plant(
        tmp_path,
        "from dotmac_kernel.settings_models import DomainSetting\n"
        "def go(db):\n    db.add(DomainSetting(key='x'))\n",
    )
    assert any(v.startswith("B ") and "builds DomainSetting" in v for v in got)
    statement = _plant(
        tmp_path,
        "from dotmac_kernel.settings_models import DomainSetting\n"
        "from sqlalchemy import update\n"
        "def go(db):\n    db.execute(update(DomainSetting).values(value_text='x'))\n",
    )
    assert any("update on a setting model" in v for v in statement)


def test_raw_sql_naming_the_tables_is_caught(tmp_path: Path) -> None:
    got = _plant(
        tmp_path,
        "from sqlalchemy import text\n"
        "def go(db):\n"
        "    db.execute(text('UPDATE domain_settings SET value_text = 1'))\n",
    )
    assert any(v.startswith("C ") for v in got)


def test_reading_the_models_with_select_is_not_a_violation(tmp_path: Path) -> None:
    assert (
        _plant(
            tmp_path,
            "from dotmac_kernel.settings_models import DomainSetting\n"
            "from sqlalchemy import select\n"
            "def go(db):\n    return db.scalars(select(DomainSetting.key)).all()\n",
        )
        == []
    )
