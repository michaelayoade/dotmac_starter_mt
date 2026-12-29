"""Opening balances, year closings and month-end revaluations.

Revision ID: ac_0009_opening_year_fx
Revises: ac_0008_intake_ends
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "ac_0009_opening_year_fx"
down_revision = "ac_0008_intake_ends"
branch_labels = None
depends_on = None

_SCHEMA = "mod_accounting"
_MONEY = sa.Numeric(20, 6)
_RATE = sa.Numeric(20, 10)
_NAMES = (
    "opening_sets",
    "opening_lines",
    "year_closes",
    "revaluations",
    "revaluation_rates",
)


def _uuid(name: str) -> sa.Column:
    return sa.Column(name, sa.Uuid(), nullable=False)


def _column(name: str, kind: sa.types.TypeEngine) -> sa.Column:
    return sa.Column(name, kind, nullable=False)


def _of(table: str, column: str, parent: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["tenant_id", column],
        [f"{_SCHEMA}.{parent}.tenant_id", f"{_SCHEMA}.{parent}.id"],
        ondelete="RESTRICT",
        name=f"fk_{table}_{column}",
    )


def _table(name: str, *items: sa.schema.SchemaItem) -> None:
    op.create_table(
        name,
        _uuid("id"),
        _uuid("tenant_id"),
        *items,
        *(
            sa.Column(
                at,
                sa.DateTime(timezone=True),
                server_default=sa.text("now()"),
                nullable=False,
            )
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
        "opening_sets",
        _column("account_set", sa.String(60)),
        _column("as_of", sa.Date()),
        _column("currency_code", sa.String(3)),
        _column("exchange_rate", _RATE),
        _column("status", sa.String(12)),
    )
    op.create_index(
        "uq_opening_sets_live",
        "opening_sets",
        ["tenant_id", "account_set", "currency_code"],
        unique=True,
        schema=_SCHEMA,
        postgresql_where=sa.text("status IN ('draft','booked')"),
    )
    _table(
        "opening_lines",
        _uuid("set_id"),
        _uuid("account_id"),
        _column("debit", _MONEY),
        _column("credit", _MONEY),
        _of("opening_lines", "set_id", "opening_sets"),
        _of("opening_lines", "account_id", "accounts"),
    )
    _table(
        "year_closes",
        _uuid("fiscal_year_id"),
        _column("status", sa.String(12)),
        sa.Column("booked_at", sa.DateTime(timezone=True)),
        _of("year_closes", "fiscal_year_id", "fiscal_years"),
    )
    _table(
        "revaluations",
        _column("as_of", sa.Date()),
        _column("status", sa.String(12)),
    )
    op.create_index(
        "uq_revaluations_booked",
        "revaluations",
        ["tenant_id", "as_of"],
        unique=True,
        schema=_SCHEMA,
        postgresql_where=sa.text("status = 'booked'"),
    )
    _table(
        "revaluation_rates",
        _uuid("revaluation_id"),
        _column("currency_code", sa.String(3)),
        _column("rate", _RATE),
        sa.UniqueConstraint(
            "tenant_id",
            "revaluation_id",
            "currency_code",
            name="uq_revaluation_rates_currency",
        ),
        _of("revaluation_rates", "revaluation_id", "revaluations"),
    )


def downgrade() -> None:
    for name in reversed(_NAMES):
        op.drop_table(name, schema=_SCHEMA)
