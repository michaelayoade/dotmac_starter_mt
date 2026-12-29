"""Impairment and revaluation of assets.

Revision ID: as_0003_valuations
Revises: as_0002_books_vehicles
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "as_0003_valuations"
down_revision = "as_0002_books_vehicles"
branch_labels = None
depends_on = None

_SCHEMA = "mod_assets"
_AMOUNTS = ("reserve", "prior_loss", "impaired", "reserve_used")
_ACCOUNTS = ("value_loss_account_id", "reserve_account_id", "impairment_account_id")


def _column(name: str, kind: sa.types.TypeEngine, **more: object) -> sa.Column:
    return sa.Column(name, kind, nullable=False, **more)


def upgrade() -> None:
    money = sa.Numeric(20, 6)
    for name in _ACCOUNTS:
        op.add_column("asset_categories", sa.Column(name, sa.Uuid()), schema=_SCHEMA)
    op.add_column(
        "asset_books", sa.Column("impairment_account_id", sa.Uuid()), schema=_SCHEMA
    )
    for name in _AMOUNTS:
        op.add_column(
            "asset_books", _column(name, money, server_default="0"), schema=_SCHEMA
        )
    op.add_column("asset_books", sa.Column("ceiling", money), schema=_SCHEMA)
    op.add_column(
        "asset_books", sa.Column("ceiling_taken", sa.Integer()), schema=_SCHEMA
    )
    op.create_table(
        "asset_valuations",
        _column("id", sa.Uuid()),
        _column("tenant_id", sa.Uuid()),
        _column("asset_id", sa.Uuid()),
        _column("way", sa.String(11)),
        _column("day", sa.Date()),
        _column("assessed", money),
        _column("currency_code", sa.String(3)),
        _column("basis", sa.String(500)),
        _column("status", sa.String(9), server_default="draft"),
        _column("created_by_id", sa.Uuid()),
        sa.Column("to_result", money),
        sa.Column("to_reserve", money),
        sa.Column("months_taken_at", sa.Integer()),
        sa.Column("before", sa.JSON()),
        *(
            _column(at, sa.DateTime(timezone=True), server_default=sa.text("now()"))
            for at in ("created_at", "updated_at")
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_asset_valuations_tenant_id_id"),
        sa.CheckConstraint(
            "currency_code ~ '^[A-Z]{3}$'",
            name="ck_asset_valuations_currency_code",
        ),
        sa.CheckConstraint(
            "way IN ('impairment', 'revaluation')", name="ck_asset_valuations_way"
        ),
        sa.CheckConstraint(
            "status IN ('draft', 'booked', 'cancelled', 'reversed')",
            name="ck_asset_valuations_status",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name="fk_asset_valuations_tenant",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "asset_id"],
            [f"{_SCHEMA}.assets.tenant_id", f"{_SCHEMA}.assets.id"],
            name="fk_asset_valuations_asset",
            ondelete="RESTRICT",
        ),
        schema=_SCHEMA,
    )
    op.execute("ALTER TABLE mod_assets.asset_valuations ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE mod_assets.asset_valuations FORCE ROW LEVEL SECURITY;")
    op.execute(
        "CREATE POLICY asset_valuations_tenant_isolation ON mod_assets.asset_valuations "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id());"
    )
    # no DELETE: an assessment is cancelled or reversed, never removed
    op.execute(
        "GRANT SELECT, INSERT, UPDATE ON mod_assets.asset_valuations TO app_user;"
    )


def downgrade() -> None:
    op.drop_table("asset_valuations", schema=_SCHEMA)
    for name in (*_AMOUNTS, "ceiling", "ceiling_taken", "impairment_account_id"):
        op.drop_column("asset_books", name, schema=_SCHEMA)
    for name in _ACCOUNTS:
        op.drop_column("asset_categories", name, schema=_SCHEMA)
