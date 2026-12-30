"""Statement layouts made on a page.

Revision ID: ac_0013_statement_layouts
Revises: ac_0012_followed_dimensions
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "ac_0013_statement_layouts"
down_revision = "ac_0012_followed_dimensions"
branch_labels = None
depends_on = None

_SCHEMA = "mod_accounting"


def _column(name: str, kind: sa.types.TypeEngine, **more: object) -> sa.Column:
    return sa.Column(name, kind, nullable=False, **more)


def _table(name: str, *items: sa.schema.SchemaItem) -> None:
    op.create_table(
        name,
        _column("id", sa.Uuid()),
        _column("tenant_id", sa.Uuid()),
        *items,
        *(
            _column(at, sa.DateTime(timezone=True), server_default=sa.text("now()"))
            for at in ("created_at", "updated_at")
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{name}_tenant_id_id"),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name=f"fk_{name}_tenant",
            ondelete="CASCADE",
        ),
        schema=_SCHEMA,
    )
    where = f"{_SCHEMA}.{name}"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {name}_tenant_isolation ON {where} "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON {where} TO app_user")


def upgrade() -> None:
    _table(
        "statement_layouts",
        _column("code", sa.String(40)),
        _column("name", sa.String(160)),
        _column("basis", sa.String(12)),
        sa.UniqueConstraint("tenant_id", "code", name="uq_statement_layouts_code"),
    )
    _table(
        "statement_layout_lines",
        _column("layout_id", sa.Uuid()),
        _column("position", sa.Integer()),
        _column("label", sa.String(160)),
        _column("from_code", sa.String(40)),
        _column("to_code", sa.String(40)),
        _column("reverse_sign", sa.Boolean()),
        _column("is_active", sa.Boolean()),
        sa.ForeignKeyConstraint(
            ["tenant_id", "layout_id"],
            [
                f"{_SCHEMA}.statement_layouts.tenant_id",
                f"{_SCHEMA}.statement_layouts.id",
            ],
            name="fk_statement_layout_lines_layout_id",
            ondelete="RESTRICT",
        ),
    )


def downgrade() -> None:
    op.drop_table("statement_layout_lines", schema=_SCHEMA)
    op.drop_table("statement_layouts", schema=_SCHEMA)
