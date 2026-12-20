"""One column-name contract for every module comment table.

A comment table that is new in a module (``project_comments``, and any later
``<subject>_comments``) uses the same column names, so one screen panel can show
any of them.  ``ticket_comments`` and ``work_order_notes`` are older shapes and
are listed, not checked.  The tables are discovered from the source, so a new one
is checked the moment it is added.
"""

from __future__ import annotations

import importlib
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
OLDER_SHAPES = frozenset(
    {"ticket_comments", "platform_ticket_comments", "work_order_notes"}
)
CONTRACT_COLUMNS = frozenset(
    {
        "id",
        "tenant_id",
        "body",
        "is_internal",
        "author_id",
        "created_at",
        "updated_at",
        "withdrawn_at",
        "withdrawn_by_id",
    }
)
# The one subject key each table adds on top of the contract columns.
SUBJECT_KEY_SUFFIX = "_id"
_TABLE = re.compile(r'__tablename__\s*=\s*"([a-z_]+_comments)"')


def _comment_tables() -> dict[str, str]:
    found: dict[str, str] = {}
    for path in sorted(REPO_ROOT.glob("packages/*/src/*/*models*.py")):
        for name in _TABLE.findall(path.read_text(encoding="utf-8")):
            if name in OLDER_SHAPES:
                continue
            module = ".".join(path.relative_to(path.parents[1]).with_suffix("").parts)
            found[name] = module
    return found


def test_the_discovery_finds_the_project_comment_table() -> None:
    assert "project_comments" in _comment_tables()


def test_every_new_comment_table_uses_the_contract_column_names() -> None:
    for table_name, module_name in _comment_tables().items():
        module = importlib.import_module(module_name)
        table = next(
            model.__table__
            for model in vars(module).values()
            if getattr(model, "__tablename__", None) == table_name
            and hasattr(model, "__table__")
        )
        columns = set(table.c.keys())
        assert CONTRACT_COLUMNS <= columns, (
            table_name,
            sorted(CONTRACT_COLUMNS - columns),
        )
        extra = columns - CONTRACT_COLUMNS
        assert all(name.endswith(SUBJECT_KEY_SUFFIX) for name in extra), (
            table_name,
            sorted(extra),
        )
        assert table.c["is_internal"].server_default is None, table_name
        assert table.c["is_internal"].default is None, table_name
        assert table.c["body"].nullable and not table.c["tenant_id"].nullable
        assert not table.c["is_internal"].nullable, table_name
        assert table.c["author_id"].nullable and not table.c["author_id"].foreign_keys
