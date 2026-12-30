"""Every table a module's steps make, and leave there, keeps the company apart.

One check for all modules: each module's steps are run in order against a
recorder. A table the application is granted anything on needs row-level
security enabled, forced and a policy, or a stated reason in ``REASONS``. A
table it is granted nothing on is out of its reach, which is the reason. A new
module or a later step is read without anybody adding it here. Not run.
"""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path
from typing import Any, Final
from unittest.mock import MagicMock

import pytest

import alembic

PACKAGES: Final = Path(__file__).resolve().parents[2] / "packages"
#: ``schema.table`` the application reads across companies, and why.
REASONS: Final[dict[str, str]] = {}

MODULES: Final = sorted(
    versions
    for versions in PACKAGES.glob("*/src/*/migrations/versions")
    if versions.parts[-3] != "dotmac_kernel"
)

_NAME: Final = r'((?:"?\w+"?\.)?"?\w+"?)'


def _bare(name: str) -> str:
    return name.replace('"', "").lower()


def _in_order(versions: Path) -> list[Any]:
    """The module's steps, each after the one it says it follows."""
    steps = []
    for path in sorted(versions.glob("*.py")):
        if path.name == "__init__.py":
            continue
        spec = importlib.util.spec_from_file_location(path.stem, path)
        step = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(step)
        steps.append(step)
    by_id = {s.revision: s for s in steps}
    ordered: list[Any] = []

    def place(step: Any) -> None:
        if step in ordered:
            return
        before = step.down_revision
        for one in before if isinstance(before, tuple) else (before,):
            if one in by_id:
                place(by_id[one])
        ordered.append(step)

    for step in steps:
        place(step)
    return ordered


def _recorder(made: set[str], statements: list[str]) -> MagicMock:
    op = MagicMock()
    op.get_bind.return_value.dialect.name = "postgresql"

    def create(name: str, *columns: object, **how: Any) -> MagicMock:
        made.add(_bare(f"{how.get('schema') or 'public'}.{name}"))
        return MagicMock()

    def drop(name: str, **how: Any) -> None:
        made.discard(_bare(f"{how.get('schema') or 'public'}.{name}"))

    def rename(old: str, new: str, **how: Any) -> None:
        schema = how.get("schema") or "public"
        made.discard(_bare(f"{schema}.{old}"))
        made.add(_bare(f"{schema}.{new}"))

    def execute(statement: object, *a: object, **k: object) -> MagicMock:
        said = str(statement)
        statements.append(said)
        for name in re.findall(
            rf"CREATE TABLE (?:IF NOT EXISTS )?{_NAME}", said, re.IGNORECASE
        ):
            made.add(_bare(name))
        for name in re.findall(
            rf"DROP TABLE (?:IF EXISTS )?{_NAME}", said, re.IGNORECASE
        ):
            made.discard(_bare(name))
        return MagicMock()

    op.create_table.side_effect = create
    op.drop_table.side_effect = drop
    op.rename_table.side_effect = rename
    op.execute.side_effect = execute
    op.get_bind.return_value.execute.side_effect = execute
    return op


def _granted(source: str) -> set[str]:
    """The tables the application is granted anything on."""
    found: set[str] = set()
    for said in source.split(";"):
        match = re.search(
            r"\bGRANT\s+(.+?)\s+ON\s+(.+?)\s+TO\s+([^;]+)", said, re.IGNORECASE | re.S
        )
        if not match or not re.search(r"\bapp_user\b", match[3]):
            continue
        on = re.sub(r"^TABLE\s+", "", match[2].strip(), flags=re.IGNORECASE)
        if re.match(r"(SCHEMA|FUNCTION|SEQUENCE|TYPE)\b", on, re.IGNORECASE):
            continue
        # a grant this cannot read may hide a table: say so, never skip it
        assert not re.search(r"ALL TABLES|[%{$]", on, re.IGNORECASE), said
        found |= {_bare(name.strip()) for name in on.split(",")}
    return found


@pytest.mark.parametrize("versions", MODULES, ids=lambda p: p.parts[-3])
def test_every_table_a_step_makes_keeps_the_company_apart(
    versions: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    made: set[str] = set()
    statements: list[str] = []
    op = _recorder(made, statements)
    real = alembic.op
    monkeypatch.setattr(alembic, "op", op)
    monkeypatch.setattr("sqlalchemy.inspect", MagicMock())
    for name, loaded in list(sys.modules.items()):
        if name.startswith("dotmac_") and getattr(loaded, "op", None) is real:
            monkeypatch.setattr(loaded, "op", op)
    for step in _in_order(versions):
        if hasattr(step, "require_prerequisites"):
            monkeypatch.setattr(step, "require_prerequisites", MagicMock())
        step.upgrade()

    source = ";\n".join(statements)
    plain = source.replace('"', "").lower()
    missing = []
    for table in sorted(made & _granted(source)):
        if table in REASONS:
            continue
        at = rf"{re.escape(table)}\b"
        for rule, asked in (
            ("enabled", rf"alter table (only )?{at}[^;]*\benable row level security"),
            ("forced", rf"alter table (only )?{at}[^;]*\bforce row level security"),
            ("policy", rf"create policy \S+\s+on {at}"),
        ):
            if not re.search(asked, plain):
                missing.append(f"{table}: {rule}")
    assert not missing, missing
