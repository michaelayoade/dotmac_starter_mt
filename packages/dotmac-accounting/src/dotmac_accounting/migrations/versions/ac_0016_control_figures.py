"""Control figures and daily totals received, and findings solved, totals booking nothing.

Revision ID: ac_0016_control_figures
Revises: ac_0015_statement_packs
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "ac_0016_control_figures"
down_revision = "ac_0015_statement_packs"
branch_labels = None
depends_on = None

_SCHEMA = "mod_accounting"


def _table(name: str, *items: sa.schema.SchemaItem) -> None:
    op.create_table(
        name,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        *items,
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
    # Append-only: nothing kept here is changed or removed.
    op.execute(f"GRANT SELECT, INSERT ON {where} TO app_user")


def _column(name: str, kind: sa.types.TypeEngine) -> sa.Column:
    return sa.Column(name, kind, nullable=False)


def _came_at() -> sa.Column:
    return sa.Column(
        "received_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("now()"),
    )


def upgrade() -> None:
    _table(
        "control_figures",
        _column("sender", sa.String(64)),
        _column("number", sa.Integer()),
        _column("content", sa.JSON()),
        _column("checksum", sa.String(64)),
        _came_at(),
        sa.UniqueConstraint(
            "tenant_id", "sender", "number", name="uq_control_figures_number"
        ),
    )
    _table(
        "received_totals",
        _column("sender", sa.String(64)),
        _column("currency", sa.String(3)),
        _column("number", sa.Integer()),
        _column("documents", sa.Integer()),
        _came_at(),
        sa.UniqueConstraint(
            "tenant_id",
            "sender",
            "currency",
            "number",
            name="uq_received_totals_number",
        ),
    )
    _table(
        "money_findings_solved",
        _column("check_code", sa.String(40)),
        _column("owner", sa.String(60)),
        _column("record_id", sa.String(255)),
        _column("what", sa.Text()),
        _column("solve", sa.Text()),
        _column("solver_right", sa.String(120)),
        sa.Column("since", sa.Date()),
        sa.Column("amount", sa.Numeric(20, 6)),
        _column("solved_on", sa.Date()),
    )
    _table(
        "totals_booking_nothing",
        _column("owner", sa.String(120)),
        _column("document_kind", sa.String(80)),
        _column("document_id", sa.String(255)),
        _column("number", sa.Integer()),
        _column("day", sa.Date()),
        _column("currency_code", sa.String(3)),
        sa.Column(
            "noted_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.UniqueConstraint(
            "tenant_id",
            "owner",
            "document_kind",
            "document_id",
            name="uq_totals_booking_nothing_document",
        ),
    )
    op.create_index(
        "ix_money_findings_solved_on",
        "money_findings_solved",
        ["tenant_id", "solved_on"],
        schema=_SCHEMA,
    )


def downgrade() -> None:
    for name in (
        "totals_booking_nothing",
        "money_findings_solved",
        "received_totals",
        "control_figures",
    ):
        op.drop_table(name, schema=_SCHEMA)
