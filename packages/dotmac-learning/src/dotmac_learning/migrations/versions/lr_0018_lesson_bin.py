"""Lessons can be deleted to the recycle bin and restored (lr_0018).

The lesson is marked; reading marks, bookmarks and notes follow it by row
policy. A lesson's number is unique among live lessons only. Removal for good
deletes the lesson and what follows it.

Revision ID: lr_0018_lesson_bin
Revises: lr_0017_announcement_departments
"""

from __future__ import annotations

from dotmac_kernel.migrations.recycle_bin import (
    add_deletion_marks,
    add_follow_policy,
    declare_removal,
    remove_deletion_marks,
    remove_follow_policy,
    withdraw_removal,
)
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import RECORD_REMOVAL_V1, resolve_depends_on

from alembic import op

revision = "lr_0018_lesson_bin"
down_revision = "lr_0017_announcement_departments"
branch_labels = None
REQUIRES = (RECORD_REMOVAL_V1.name,)
depends_on = resolve_depends_on(REQUIRES)

_SCHEMA = "mod_learning"
_CHILDREN = (
    ("chapter_reads", "chapter_id"),
    ("subtopic_reads", "chapter_id"),
    ("chapter_bookmarks", "chapter_id"),
    ("chapter_notes", "chapter_id"),
)
_OLD = "uq_chapters_tenant_course_number"
_NEW = "uq_chapters_live_course_number"
_COLUMNS = ["tenant_id", "course_id", "number"]


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    add_deletion_marks("chapters", schema=_SCHEMA)
    op.drop_constraint(_OLD, "chapters", schema=_SCHEMA, type_="unique")
    op.execute(
        f"CREATE UNIQUE INDEX {_NEW} ON {_SCHEMA}.chapters "
        "(tenant_id, course_id, number) WHERE deleted_at IS NULL"
    )
    for table, column in _CHILDREN:
        add_follow_policy(table, schema=_SCHEMA, column=column, parent="chapters")
    declare_removal("chapters", schema=_SCHEMA, children=_CHILDREN, number="number")


def downgrade() -> None:
    # with the policy forced, the check would see no row at all
    op.execute(f"ALTER TABLE {_SCHEMA}.chapters NO FORCE ROW LEVEL SECURITY")
    # dropping the marks would show every deleted lesson again
    op.execute(
        f"DO $$ BEGIN IF EXISTS (SELECT 1 FROM {_SCHEMA}.chapters "  # noqa: S608
        "WHERE deleted_at IS NOT NULL) THEN "
        "RAISE EXCEPTION 'deleted lessons exist: not going back'; END IF; END $$"
    )
    withdraw_removal(schema=_SCHEMA, record_table="chapters")
    for table, column in _CHILDREN:
        remove_follow_policy(table, schema=_SCHEMA, column=column)
    op.execute(f"DROP INDEX {_SCHEMA}.{_NEW}")
    op.create_unique_constraint(_OLD, "chapters", _COLUMNS, schema=_SCHEMA)
    remove_deletion_marks("chapters", schema=_SCHEMA)
    op.execute(f"ALTER TABLE {_SCHEMA}.chapters FORCE ROW LEVEL SECURITY")
