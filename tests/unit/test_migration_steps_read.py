"""D-2443: what the reading of the database steps finds. Each example is a step
of a made-up module whose schema is ``mod_mine``. Written, never run.
"""

from __future__ import annotations

from pathlib import Path
from textwrap import dedent

import pytest

from scripts.migration_steps import schema_faults, steps

OWNERS = [("mod_mine", "mine"), ("mod_theirs", "theirs"), (None, "kernel")]
HEAD = """\
import sqlalchemy as sa
from alembic import op
revision = "{label}_0001"
down_revision = None
branch_labels = ("{label}",)
depends_on = {after}

"""
FOUND = {
    # D-2440 and D-2441 as they were
    "a schema nobody has, in a constant": (
        """\
        _SCHEMA = "payments"
        def upgrade():
            op.add_column("intents", sa.Column("mark", sa.Text()), schema=_SCHEMA)
        """,
        ("nowhere", "names payments"),
    ),
    "only taken down": (
        """\
        def downgrade():
            op.drop_column("suspensions", "hold_id", schema="people")
        """,
        ("nowhere", "names people"),
    ),
    "a table without one": (
        """\
        def upgrade():
            op.create_index("ix_rows", "rows", ["id"])
        """,
        ("bare", "no schema for create_index"),
    ),
    "a constraint without one": (
        """\
        def upgrade():
            op.create_check_constraint("ck_rows", "rows", "a > 0", schema=None)
        """,
        ("bare", "no schema for create_check_constraint"),
    ),
    "a foreign key without one": (
        """\
        def upgrade():
            op.create_table(
                "rows",
                sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
                schema="mod_mine",
            )
        """,
        ("bare", "no schema for tenants.id"),
    ),
    "a foreign key to another module": (
        """\
        def upgrade():
            op.add_column(
                "rows",
                sa.Column("theirs_id", sa.Uuid(), sa.ForeignKey("mod_theirs.a.id")),
                schema="mod_mine",
            )
        """,
        ("schema", "names mod_theirs"),
    ),
    "a foreign key made later": (
        """\
        def upgrade():
            op.create_foreign_key(
                "fk", "rows", "a", ["a_id"], ["id"],
                source_schema="mod_mine", referent_schema="theirs",
            )
        """,
        ("nowhere", "names theirs"),
    ),
    "SQL through a loop": (
        """\
        def upgrade():
            for table in ("mod_mine.rows", "mine.lines"):
                op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        """,
        ("nowhere", "names mine"),
    ),
    "SQL through a function, without one": (
        """\
        def _move(old, new):
            op.execute(f"UPDATE settings SET domain = '{new}' WHERE domain = '{old}'")
        def upgrade():
            _move("a", "b")
        """,
        ("bare", "no schema for settings"),
    ),
    "the second table of a lock": (
        """\
        def upgrade():
            op.execute("LOCK TABLE mod_mine.a, b IN ACCESS EXCLUSIVE MODE")
        """,
        ("bare", "no schema for b"),
    ),
    "a right given": (
        """\
        def upgrade():
            op.execute("GRANT SELECT ON mine.rows TO app_user")
        """,
        ("nowhere", "names mine"),
    ),
    "a schema that can't be read": (
        """\
        import os
        def upgrade():
            op.drop_table("rows", schema=os.environ["SCHEMA"])
        """,
        ("unseen", "schema not readable for drop_table"),
    ),
}
FINE = {
    "its own, everybody's and PostgreSQL's": """\
        _S = "mod_mine"
        def upgrade():
            op.create_table(
                "rows",
                sa.ForeignKeyConstraint(["tenant_id"], ["public.tenants.id"]),
                schema=_S,
            )
            op.execute(f"GRANT SELECT ON {_S}.rows TO app_user, platform_api")
            op.execute(f"REVOKE ALL ON {_S}.rows FROM PUBLIC")
            op.execute(
                f"WITH old AS (SELECT id FROM {_S}.rows) "
                f"DELETE FROM {_S}.rows r USING old WHERE r.id IN (SELECT id FROM old)"
            )
            op.execute("SELECT 1 FROM pg_class WHERE relname IS DISTINCT FROM kept")
        """,
    "another module's, asked for first": """\
        def upgrade():
            op.execute(
                "DO $$ BEGIN IF to_regclass('mod_theirs.a') IS NOT NULL THEN "
                "UPDATE mod_theirs.a SET b = 1; END IF; END $$"
            )
        """,
}


def _read(root: Path, body: str, label: str = "mine", after: str = "None") -> set:
    folder = root / f"packages/dotmac-{label}/src/dotmac_{label}/migrations/versions"
    folder.mkdir(parents=True)
    text = HEAD.format(label=label, after=after) + dedent(body)
    (folder / f"{label}_0001.py").write_text(text, encoding="utf-8")
    return {(f.kind, f.text) for f in schema_faults(root, OWNERS, steps(root))}


@pytest.mark.parametrize(("body", "said"), FOUND.values(), ids=FOUND)
def test_it_is_found(tmp_path: Path, body: str, said: tuple[str, str]) -> None:
    assert _read(tmp_path, body) == {said}


@pytest.mark.parametrize("body", FINE.values(), ids=FINE)
def test_it_is_fine(tmp_path: Path, body: str) -> None:
    assert _read(tmp_path, body) == set()


def test_another_modules_schema_is_fine_where_the_step_depends_on_it(
    tmp_path: Path,
) -> None:
    body = FOUND["a foreign key to another module"][0]
    assert _read(tmp_path, body, after='"theirs_0001"') == set()


def test_the_kernels_own_steps_may_leave_public_out(tmp_path: Path) -> None:
    body = FOUND["a table without one"][0]
    assert _read(tmp_path, body, label="kernel") == set()
    # but not name a schema nobody has
    body = FOUND["only taken down"][0]
    assert ("nowhere", "names people") in _read(tmp_path / "b", body, label="kernel")


def test_a_helper_beside_the_steps_is_read_with_what_the_step_gives(
    tmp_path: Path,
) -> None:
    beside = tmp_path / "packages/dotmac-mine/src/dotmac_mine/migrations"
    beside.mkdir(parents=True)
    (beside / "ddl.py").write_text(
        dedent(
            """\
            from alembic import op
            SCHEMA = "mod_mine"
            def lock(name, where=SCHEMA):
                op.execute(f"LOCK TABLE {where}.{name} IN SHARE MODE")
            """
        ),
        encoding="utf-8",
    )
    body = """\
        from dotmac_mine.migrations import ddl
        def upgrade():
            ddl.lock("rows")
            ddl.lock("rows", where="mine")
            op.drop_table("rows", schema=ddl.SCHEMA)
        """
    assert _read(tmp_path, body) == {("nowhere", "names mine")}
