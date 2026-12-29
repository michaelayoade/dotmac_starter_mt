"""Who came to a class session (lr_0013). Additive: one tenant table under
forced row security.

Revision ID: lr_0013_session_attendance
Revises: lr_0012_completion_capability
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import (
    MODULE_DATABASE_ROLES_V1,
    PARTY_PERSON_CATALOG_V1,
    TENANT_SCOPE_CATALOG_V1,
    resolve_depends_on,
)

from alembic import op

revision = "lr_0013_session_attendance"
down_revision = "lr_0012_completion_capability"
branch_labels = None
REQUIRES = (
    TENANT_SCOPE_CATALOG_V1.name,
    MODULE_DATABASE_ROLES_V1.name,
    PARTY_PERSON_CATALOG_V1.name,
)
depends_on = resolve_depends_on(REQUIRES)

_SCHEMA = "mod_learning"
_TABLE = "session_attendance"


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    op.create_table(
        "session_attendance",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("session_id", sa.Uuid(), nullable=False),
        sa.Column("person_id", sa.Uuid(), nullable=False),
        sa.Column("came", sa.Boolean(), nullable=False),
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
            "tenant_id", "session_id", "person_id", name="uq_session_attendance_person"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "session_id"],
            [f"{_SCHEMA}.class_sessions.tenant_id", f"{_SCHEMA}.class_sessions.id"],
            ondelete="CASCADE",
            name="fk_session_attendance_session",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "person_id"],
            ["public.parties.tenant_id", "public.parties.id"],
            ondelete="CASCADE",
            name="fk_session_attendance_person",
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_session_attendance_person_id",
        _TABLE,
        ["person_id"],
        schema=_SCHEMA,
    )
    where = f"{_SCHEMA}.{_TABLE}"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {_TABLE}_tenant_isolation ON {where} "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute(
        f"GRANT SELECT, INSERT, UPDATE, DELETE ON {where} TO app_user, platform_api"
    )


def downgrade() -> None:
    op.drop_table("session_attendance", schema=_SCHEMA)
