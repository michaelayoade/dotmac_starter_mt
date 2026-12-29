"""What the daily money checks found, and when each last ran.

Revision ID: ac_0010_money_checks
Revises: ac_0009_opening_year_fx
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "ac_0010_money_checks"
down_revision = "ac_0009_opening_year_fx"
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
        _column("check_code", sa.String(40)),
        _column("owner", sa.String(60)),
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


def upgrade() -> None:
    _table(
        "money_exceptions",
        _column("record_kind", sa.String(80)),
        _column("record_id", sa.String(255)),
        _column("what", sa.Text()),
        _column("solve", sa.Text()),
        _column("solver_right", sa.String(120)),
        sa.Column("since", sa.Date()),
        sa.Column("amount", sa.Numeric(20, 6)),
    )
    op.create_index(
        "ix_money_exceptions_check",
        "money_exceptions",
        ["tenant_id", "check_code", "owner"],
        schema=_SCHEMA,
    )
    # A run replaces its findings, which are read from the records themselves.
    op.execute(
        f"GRANT SELECT, INSERT, DELETE ON {_SCHEMA}.money_exceptions TO app_user"
    )
    _table(
        "money_check_runs",
        _column("ran_at", sa.DateTime(timezone=True)),
        _column("found", sa.Integer()),
        _column("failed", sa.Boolean()),
        sa.UniqueConstraint(
            "tenant_id", "check_code", "owner", name="uq_money_check_runs_check"
        ),
    )
    op.execute(
        f"GRANT SELECT, INSERT, UPDATE ON {_SCHEMA}.money_check_runs TO app_user"
    )


def downgrade() -> None:
    op.drop_table("money_check_runs", schema=_SCHEMA)
    op.drop_table("money_exceptions", schema=_SCHEMA)
