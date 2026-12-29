"""The company's return conditions; the condition of a piece and of a line.

Revision ID: iv_0006_returned_pieces
Revises: iv_0005_levels_requests
Create Date: 2026-12-26
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "iv_0006_returned_pieces"
down_revision = "iv_0005_levels_requests"
branch_labels = None
REQUIRES = ("tenant_scope_catalog.v1", "module_database_roles.v1")
depends_on = resolve_depends_on(REQUIRES)

_S = "mod_inventory"
_T = "return_conditions"
#: table to the foreign key's name, as the model has it
_LINKS = {
    "serials": "fk_inventory_serials_condition",
    "stock_document_lines": "fk_stock_document_lines_condition",
}


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    op.create_table(
        _T,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("code", sa.String(40), nullable=False),
        sa.Column("name", sa.String(160), nullable=False),
        sa.Column("free", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("valued", sa.String(7), nullable=False, server_default="cost"),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name=f"fk_{_T}_tenant",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{_T}_tenant_id_id"),
        sa.UniqueConstraint("tenant_id", "code", name="uq_return_conditions_code"),
        sa.CheckConstraint(
            "valued IN ('cost', 'nothing')", name="ck_return_conditions_valued"
        ),
        schema=_S,
    )
    where = f"{_S}.{_T}"
    same = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {_T}_tenant_isolation ON {where} "
        f"USING ({same}) WITH CHECK ({same})"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {where} TO app_user")
    for table, name in _LINKS.items():
        op.add_column(
            table, sa.Column("condition", sa.Uuid(), nullable=True), schema=_S
        )
        op.create_foreign_key(
            name,
            table,
            _T,
            ["tenant_id", "condition"],
            ["tenant_id", "id"],
            source_schema=_S,
            referent_schema=_S,
            ondelete="RESTRICT",
        )
    op.create_index(
        "ix_stock_document_lines_condition",
        "stock_document_lines",
        ["tenant_id", "condition"],
        schema=_S,
    )


def downgrade() -> None:
    used = " OR ".join(
        f"EXISTS (SELECT 1 FROM {_S}.{table} WHERE condition IS NOT NULL)"  # noqa: S608
        for table in _LINKS
    )
    if op.get_bind().scalar(sa.text(f"SELECT {used}")):
        raise RuntimeError("returned pieces carry a condition; not dropped")
    op.drop_index(
        "ix_stock_document_lines_condition", "stock_document_lines", schema=_S
    )
    for table, name in _LINKS.items():
        op.drop_constraint(name, table, schema=_S, type_="foreignkey")
        op.drop_column(table, "condition", schema=_S)
    op.drop_table(_T, schema=_S)
