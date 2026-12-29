"""A reading mark, bookmark or note names a lesson of its own company (lr_0019).

The six keys of ``chapter_reads``, ``subtopic_reads``, ``chapter_bookmarks``
and ``chapter_notes`` named a lesson or a course by its id alone, so the
database would have taken another company's. Each is made again with the
company. No row is rewritten; a row that doesn't fit stops the step.

Revision ID: lr_0019_company_keys
Revises: lr_0018_lesson_bin
"""

from __future__ import annotations

from alembic import op

revision = "lr_0019_company_keys"
down_revision = "lr_0018_lesson_bin"
branch_labels = None
depends_on = None

_SCHEMA = "mod_learning"
#: (table, column, table it names)
_KEYS = (
    ("chapter_reads", "chapter_id", "chapters"),
    ("subtopic_reads", "chapter_id", "chapters"),
    ("chapter_bookmarks", "course_id", "courses"),
    ("chapter_bookmarks", "chapter_id", "chapters"),
    ("chapter_notes", "course_id", "courses"),
    ("chapter_notes", "chapter_id", "chapters"),
)
_UNIQUE = "uq_chapters_tenant_id_id"
_TABLES = ("courses", "chapters", *dict.fromkeys(table for table, _, _ in _KEYS))


def _new_name(table: str, column: str) -> str:
    return f"fk_{table}_tenant_{column.removesuffix('_id')}"


def _old_name(table: str, column: str) -> str:
    """The name the database gave the key in ``lr_0002``."""
    return f"{table}_{column}_fkey"


def _forced(on: bool) -> None:
    """With the policies forced, the owner's check would see no row at all."""
    word = "FORCE" if on else "NO FORCE"
    for table in _TABLES:
        op.execute(f"ALTER TABLE {_SCHEMA}.{table} {word} ROW LEVEL SECURITY")


def _refuse_what_does_not_fit() -> None:
    for table, column, parent in _KEYS:
        # names are this file's own
        op.execute(
            f"DO $$ BEGIN IF EXISTS (SELECT 1 FROM {_SCHEMA}.{table} c "  # noqa: S608
            f"WHERE NOT EXISTS (SELECT 1 FROM {_SCHEMA}.{parent} p "
            f"WHERE p.id = c.{column} AND p.tenant_id = c.tenant_id)) THEN "
            f"RAISE EXCEPTION 'learning: a row of {table} names in {column} a "
            "record that is not of its own company. Nothing was changed; put "
            "the row right, then run the step again.'; END IF; END $$"
        )


def upgrade() -> None:
    _forced(False)
    _refuse_what_does_not_fit()
    op.create_unique_constraint(
        _UNIQUE, "chapters", ["tenant_id", "id"], schema=_SCHEMA
    )
    for table, column, parent in _KEYS:
        op.drop_constraint(
            _old_name(table, column), table, schema=_SCHEMA, type_="foreignkey"
        )
        op.create_foreign_key(
            _new_name(table, column),
            table,
            parent,
            ["tenant_id", column],
            ["tenant_id", "id"],
            source_schema=_SCHEMA,
            referent_schema=_SCHEMA,
            ondelete="CASCADE",
        )
    _forced(True)


def downgrade() -> None:
    _forced(False)
    for table, column, parent in _KEYS:
        op.drop_constraint(
            _new_name(table, column), table, schema=_SCHEMA, type_="foreignkey"
        )
        op.create_foreign_key(
            _old_name(table, column),
            table,
            parent,
            [column],
            ["id"],
            source_schema=_SCHEMA,
            referent_schema=_SCHEMA,
            ondelete="CASCADE",
        )
    op.drop_constraint(_UNIQUE, "chapters", schema=_SCHEMA, type_="unique")
    _forced(True)
