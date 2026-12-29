"""Fiscal positions and their exchanges.

Revision ID: tx_0011_fiscal_positions
Revises: tx_0010_road_payments
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "tx_0011_fiscal_positions"
down_revision = "tx_0010_road_payments"
branch_labels = None
depends_on = None

_SCHEMA = "mod_tax"
_POSITIONS = "fiscal_positions"
_MAPS = "fiscal_position_maps"


def _record(table: str) -> tuple:
    return (
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        *(
            sa.Column(
                name,
                sa.DateTime(timezone=True),
                server_default=sa.text("now()"),
                nullable=False,
            )
            for name in ("created_at", "updated_at")
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{table}_tenant_id_id"),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name=f"fk_{table}_tenant",
            ondelete="CASCADE",
        ),
    )


def _within_the_company(table: str) -> None:
    where = f"{_SCHEMA}.{table}"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {table}_tenant_isolation ON {where} "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {where} TO app_user")


def upgrade() -> None:
    op.create_table(
        _POSITIONS,
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("note", sa.String(400)),
        sa.Column("active", sa.Boolean(), server_default=sa.true(), nullable=False),
        *_record(_POSITIONS),
        sa.UniqueConstraint("tenant_id", "name", name="uq_fiscal_positions_name"),
        schema=_SCHEMA,
    )
    _within_the_company(_POSITIONS)
    op.create_table(
        _MAPS,
        sa.Column("position_id", sa.Uuid(), nullable=False),
        sa.Column("line_number", sa.Integer(), nullable=False),
        sa.Column("from_code_id", sa.Uuid()),
        sa.Column("to_code_id", sa.Uuid()),
        sa.Column("from_account_id", sa.Uuid()),
        sa.Column("to_account_id", sa.Uuid()),
        sa.Column("no_tax", sa.Boolean(), server_default=sa.false(), nullable=False),
        *_record(_MAPS),
        sa.UniqueConstraint(
            "tenant_id", "position_id", "line_number", name=f"uq_{_MAPS}_line"
        ),
        sa.UniqueConstraint(
            "tenant_id", "position_id", "from_code_id", name="uq_fiscal_maps_code"
        ),
        sa.UniqueConstraint(
            "tenant_id",
            "position_id",
            "from_account_id",
            name="uq_fiscal_maps_account",
        ),
        sa.CheckConstraint(
            "(from_code_id IS NOT NULL AND from_account_id IS NULL "
            "AND to_account_id IS NULL AND (to_code_id IS NOT NULL) <> no_tax) "
            "OR (from_account_id IS NOT NULL AND from_code_id IS NULL "
            "AND to_code_id IS NULL AND NOT no_tax AND to_account_id IS NOT NULL)",
            name="ck_fiscal_position_maps_one",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "position_id"],
            [f"{_SCHEMA}.{_POSITIONS}.tenant_id", f"{_SCHEMA}.{_POSITIONS}.id"],
            name=f"fk_{_MAPS}_position_id",
            ondelete="RESTRICT",
        ),
        *(
            sa.ForeignKeyConstraint(
                ["tenant_id", column],
                [f"{_SCHEMA}.tax_codes.tenant_id", f"{_SCHEMA}.tax_codes.id"],
                name=f"fk_{_MAPS}_{column}",
                ondelete="RESTRICT",
            )
            for column in ("from_code_id", "to_code_id")
        ),
        schema=_SCHEMA,
    )
    _within_the_company(_MAPS)


def downgrade() -> None:
    op.drop_table(_MAPS, schema=_SCHEMA)
    op.drop_table(_POSITIONS, schema=_SCHEMA)
