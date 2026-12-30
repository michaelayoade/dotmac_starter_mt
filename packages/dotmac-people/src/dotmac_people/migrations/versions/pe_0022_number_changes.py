"""pe_0022_number_changes: a person's own change to a private number, waiting
for HR, under forced row security. The number is sealed and cleared once
decided.

Revision ID: pe_0022_number_changes
Revises: pe_0021_recruitment_page
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "pe_0022_number_changes"
down_revision = "pe_0021_recruitment_page"
branch_labels = None

REQUIRES = ("tenant_scope_catalog.v1", "module_database_roles.v1")
depends_on = resolve_depends_on(REQUIRES)

_SCHEMA = "mod_people"
_NAME = "number_changes"


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    op.create_table(
        _NAME,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        *(
            sa.Column(
                stamp,
                sa.DateTime(timezone=True),
                server_default=sa.text("now()"),
                nullable=False,
            )
            for stamp in ("created_at", "updated_at")
        ),
        sa.Column("employee_id", sa.Uuid(), nullable=False),
        sa.Column("which", sa.String(8), nullable=False),
        sa.Column("new_secret_sealed", sa.Text()),
        sa.Column("new_changed", sa.DateTime(timezone=True)),
        sa.Column("status", sa.String(7), nullable=False),
        sa.Column("refusal", sa.String(400)),
        sa.Column("decided_by", sa.Uuid()),
        sa.Column("decided_at", sa.DateTime(timezone=True)),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{_NAME}_tenant_id_id"),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name=f"fk_{_NAME}_tenant",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "employee_id"],
            [f"{_SCHEMA}.employees.tenant_id", f"{_SCHEMA}.employees.id"],
            name=f"fk_{_NAME}_employee_id",
            ondelete="RESTRICT",
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "uq_number_change_waiting",
        _NAME,
        ["tenant_id", "employee_id", "which"],
        unique=True,
        schema=_SCHEMA,
        postgresql_where=sa.text("status = 'asked'"),
    )
    where = f"{_SCHEMA}.{_NAME}"
    same = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {_NAME}_tenant_isolation ON {where} "
        f"USING ({same}) WITH CHECK ({same})"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON {where} TO app_user")


def downgrade() -> None:
    op.drop_table(_NAME, schema=_SCHEMA)
