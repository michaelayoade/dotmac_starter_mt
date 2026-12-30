"""The departments an announcement is for (lr_0017). Additive: one tenant table
under forced row security. Going back is refused while one is named: the post
would then be read by everybody.

Revision ID: lr_0017_announcement_departments
Revises: lr_0016_activity_retired
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import (
    MODULE_DATABASE_ROLES_V1,
    TENANT_SCOPE_CATALOG_V1,
    resolve_depends_on,
)

from alembic import op

revision = "lr_0017_announcement_departments"
down_revision = "lr_0016_activity_retired"
branch_labels = None
REQUIRES = (TENANT_SCOPE_CATALOG_V1.name, MODULE_DATABASE_ROLES_V1.name)
depends_on = resolve_depends_on(REQUIRES)

_SCHEMA = "mod_learning"
_TABLE = "announcement_departments"
_WHERE = f"{_SCHEMA}.{_TABLE}"


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    op.create_table(
        "announcement_departments",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("announcement_id", sa.Uuid(), nullable=False),
        sa.Column("department_id", sa.Uuid(), nullable=False),
        *(
            sa.Column(
                stamp,
                sa.DateTime(timezone=True),
                server_default=sa.text("now()"),
                nullable=False,
            )
            for stamp in ("created_at", "updated_at")
        ),
        sa.UniqueConstraint(
            "tenant_id",
            "announcement_id",
            "department_id",
            name="uq_announcement_departments_one",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "announcement_id"],
            [f"{_SCHEMA}.announcements.tenant_id", f"{_SCHEMA}.announcements.id"],
            ondelete="CASCADE",
            name="fk_announcement_departments_announcement",
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_announcement_departments_department",
        _TABLE,
        ["tenant_id", "department_id"],
        schema=_SCHEMA,
    )
    op.execute(f"ALTER TABLE {_WHERE} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {_WHERE} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {_TABLE}_tenant_isolation ON {_WHERE} "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute(
        f"GRANT SELECT, INSERT, UPDATE, DELETE ON {_WHERE} TO app_user, platform_api"
    )


def downgrade() -> None:
    # with the policy forced, the check would see no row at all
    op.execute(f"ALTER TABLE {_WHERE} NO FORCE ROW LEVEL SECURITY")
    op.execute(
        f"DO $$ BEGIN IF EXISTS (SELECT 1 FROM {_WHERE}) "  # noqa: S608
        "THEN RAISE EXCEPTION 'department announcements exist: not going back'; "
        "END IF; END $$"
    )
    op.drop_table("announcement_departments", schema=_SCHEMA)
