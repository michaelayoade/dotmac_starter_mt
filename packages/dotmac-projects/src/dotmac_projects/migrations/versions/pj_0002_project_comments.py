"""Comments on projects and tasks.

Revision ID: pj_0002_project_comments
Revises: pj_0001_projects
Create Date: 2026-12-19

One new table, ``mod_projects.project_comments``; no released table changes.
A comment belongs to a project, and optionally to one of that project's tasks.
``project_id`` is always set, so the composite key ``(tenant_id, project_id,
task_id)`` makes a task of another project impossible.  Both keys cascade, like
the module's other tables.

The text is never edited.  A trigger allows exactly these changes after insert:
withdraw an active comment once (the line stays and the text is hidden), and
blank the text of a withdrawn comment, in the same statement as the withdrawal
or later.  A withdrawal cannot be undone or reassigned.  The author, date,
subject, tenant and internal flag are frozen.  The trigger fires on UPDATE
only, so removing a project or task still removes its comments.  Its function
runs with the caller's rights, pins ``search_path`` and is not executable by PUBLIC.
Its messages never include the comment text.

Access: row-level security is enabled and forced.  Everything is revoked from
PUBLIC, ``app_user`` and ``platform_api`` first, then ``app_user`` receives
SELECT, INSERT and UPDATE on four columns only (``body``, ``withdrawn_at``,
``withdrawn_by_id``, ``updated_at``).  The request role cannot remove a comment,
and ``platform_api`` has no access.

Every CHECK is written so that it cannot evaluate to NULL (PostgreSQL accepts a
row whose CHECK is unknown).
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa

from alembic import op

revision = "pj_0002_project_comments"
down_revision = "pj_0001_projects"
branch_labels = None
depends_on = None

_SCHEMA = "mod_projects"
_TABLE = "project_comments"
_QUALIFIED = f"{_SCHEMA}.{_TABLE}"
_FUNCTION = f"{_SCHEMA}.project_comments_guard"

# Frozen copies: a released migration must not change if the model later does.
# tests/architecture/test_projects_module.py asserts these equal the model today.
COMMENT_BODY_CHECK = (
    "withdrawn_at IS NOT NULL OR (body IS NOT NULL AND btrim(body, E' "
    "\\u0009\\u000a\\u000b\\u000c\\u000d\\u001c\\u001d\\u001e\\u001f\\u0085\\u00a0"
    "\\u1680\\u2000\\u2001\\u2002\\u2003\\u2004\\u2005\\u2006\\u2007\\u2008\\u2009"
    "\\u200a\\u2028\\u2029\\u202f\\u205f\\u3000') <> '')"
)
COMMENT_WITHDRAWN_CHECK = (
    "(withdrawn_at IS NULL AND withdrawn_by_id IS NULL) OR "
    "(withdrawn_at IS NOT NULL AND withdrawn_by_id IS NOT NULL)"
)

# The only columns the application role may change after insert.
_UPDATABLE = ("body", "withdrawn_at", "withdrawn_by_id", "updated_at")

_GUARD_FUNCTION = f"""
CREATE FUNCTION {_FUNCTION}() RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
    IF NEW.id IS DISTINCT FROM OLD.id
       OR NEW.tenant_id IS DISTINCT FROM OLD.tenant_id
       OR NEW.project_id IS DISTINCT FROM OLD.project_id
       OR NEW.task_id IS DISTINCT FROM OLD.task_id
       OR NEW.is_internal IS DISTINCT FROM OLD.is_internal
       OR NEW.author_id IS DISTINCT FROM OLD.author_id
       OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
        RAISE EXCEPTION 'project comment subject, author and date are fixed'
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF OLD.withdrawn_at IS NOT NULL THEN
        IF NEW.withdrawn_at IS DISTINCT FROM OLD.withdrawn_at
           OR NEW.withdrawn_by_id IS DISTINCT FROM OLD.withdrawn_by_id THEN
            RAISE EXCEPTION 'project comment withdrawal is final'
                USING ERRCODE = 'restrict_violation';
        END IF;
    ELSIF NEW.withdrawn_at IS NULL THEN
        RAISE EXCEPTION 'an active project comment can only be withdrawn'
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF NEW.body IS NOT NULL AND NEW.body IS DISTINCT FROM OLD.body THEN
        RAISE EXCEPTION 'project comment text cannot be edited'
            USING ERRCODE = 'restrict_violation';
    END IF;
    RETURN NEW;
END;
$$
"""


def _timestamps() -> list[sa.Column[Any]]:
    return [
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    ]


def upgrade() -> None:
    bind = op.get_bind()
    previous = str(
        bind.scalar(sa.text("SELECT pg_catalog.current_setting('lock_timeout')"))
    )
    bind.execute(sa.text("SELECT pg_catalog.set_config('lock_timeout', '5s', true)"))

    op.create_table(
        _TABLE,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("task_id", sa.Uuid(), nullable=True),
        sa.Column("body", sa.Text(), nullable=True),
        # No server default: every caller must say whether the comment is internal.
        sa.Column("is_internal", sa.Boolean(), nullable=False),
        sa.Column("author_id", sa.Uuid(), nullable=True),
        sa.Column("withdrawn_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("withdrawn_by_id", sa.Uuid(), nullable=True),
        *_timestamps(),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name="fk_project_comments_tenant",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "project_id"],
            ["mod_projects.projects.tenant_id", "mod_projects.projects.id"],
            ondelete="CASCADE",
            name="fk_project_comments_project",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "project_id", "task_id"],
            [
                "mod_projects.project_tasks.tenant_id",
                "mod_projects.project_tasks.project_id",
                "mod_projects.project_tasks.id",
            ],
            ondelete="CASCADE",
            name="fk_project_comments_task",
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_project_comments_tenant_id_id"),
        sa.CheckConstraint(
            COMMENT_WITHDRAWN_CHECK, name="ck_project_comments_withdrawn"
        ),
        sa.CheckConstraint(COMMENT_BODY_CHECK, name="ck_project_comments_body"),
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_project_comments_subject",
        _TABLE,
        ["tenant_id", "project_id", "task_id", "created_at", "id"],
        schema=_SCHEMA,
    )

    op.execute(_GUARD_FUNCTION)
    op.execute(f"REVOKE ALL ON FUNCTION {_FUNCTION}() FROM PUBLIC;")
    op.execute(
        f"CREATE TRIGGER project_comments_guard BEFORE UPDATE ON {_QUALIFIED} "
        f"FOR EACH ROW EXECUTE FUNCTION {_FUNCTION}();"
    )

    op.execute(f"ALTER TABLE {_QUALIFIED} ENABLE ROW LEVEL SECURITY;")
    op.execute(f"ALTER TABLE {_QUALIFIED} FORCE ROW LEVEL SECURITY;")
    op.execute(
        f"CREATE POLICY {_TABLE}_tenant_isolation ON {_QUALIFIED} "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id());"
    )
    # Start from nothing, so the rights below are exact even where the
    # database has default privileges for every schema.
    op.execute(f"REVOKE ALL ON {_QUALIFIED} FROM PUBLIC, app_user, platform_api;")
    op.execute(f"GRANT SELECT, INSERT ON {_QUALIFIED} TO app_user;")
    op.execute(f"GRANT UPDATE ({', '.join(_UPDATABLE)}) ON {_QUALIFIED} TO app_user;")

    # Restore explicitly so later migration owners inherit no timeout change.
    bind.execute(
        sa.text("SELECT pg_catalog.set_config('lock_timeout', :previous, true)"),
        {"previous": previous},
    )


def downgrade() -> None:
    bind = op.get_bind()
    previous_lock = str(
        bind.scalar(sa.text("SELECT pg_catalog.current_setting('lock_timeout')"))
    )
    previous_rls = str(
        bind.scalar(sa.text("SELECT pg_catalog.current_setting('row_security')"))
    )
    bind.execute(sa.text("SELECT pg_catalog.set_config('lock_timeout', '5s', true)"))
    # FORCE RLS filters a role without BYPASSRLS to zero rows when the tenant
    # setting is unset, which would read "empty" and drop the table with its
    # data.  With row_security off PostgreSQL errors instead of filtering, so the
    # probe below fails closed.
    bind.execute(sa.text("SELECT pg_catalog.set_config('row_security', 'off', true)"))
    op.execute(f"LOCK TABLE {_QUALIFIED} IN ACCESS EXCLUSIVE MODE")
    if bind.scalar(
        # B608: _QUALIFIED is a module-owned schema.table literal; no input reaches this probe.
        sa.text(f"SELECT EXISTS (SELECT 1 FROM {_QUALIFIED})")  # noqa: S608 # nosec B608
    ):
        # Comments are the only record of what was said: rolling the schema back
        # cannot discard them, so recovery needs a forward correction.
        raise RuntimeError("cannot downgrade pj_0002: project comments exist")

    op.drop_index("ix_project_comments_subject", _TABLE, schema=_SCHEMA)
    op.drop_table(_TABLE, schema=_SCHEMA)
    op.execute(f"DROP FUNCTION {_FUNCTION}();")

    bind.execute(
        sa.text("SELECT pg_catalog.set_config('row_security', :previous, true)"),
        {"previous": previous_rls},
    )
    bind.execute(
        sa.text("SELECT pg_catalog.set_config('lock_timeout', :previous, true)"),
        {"previous": previous_lock},
    )
