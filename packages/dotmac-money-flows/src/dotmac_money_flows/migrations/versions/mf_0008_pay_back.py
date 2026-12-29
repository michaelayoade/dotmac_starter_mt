"""Requests to pay credit back; what is held shown with the waiting charges.

Revision ID: mf_0008_pay_back
Revises: mf_0007_paid_waiting

Three new tables and two nullable columns. No row changes.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "mf_0008_pay_back"
down_revision = "mf_0007_paid_waiting"
branch_labels = None
depends_on = None

_SCHEMA = "mod_mflows"


def _moment(name: str) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=True)


def _table(name: str, *columns: sa.Column, unique: tuple = ()) -> None:
    op.create_table(
        name,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        *columns,
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="CASCADE"
        ),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{name}_id"),
        *unique,
        schema=_SCHEMA,
    )
    op.execute(
        f"""
        ALTER TABLE {_SCHEMA}.{name} ENABLE ROW LEVEL SECURITY;
        ALTER TABLE {_SCHEMA}.{name} FORCE ROW LEVEL SECURITY;
        CREATE POLICY {name}_tenant_isolation ON {_SCHEMA}.{name}
            USING (tenant_id = public.app_current_tenant_id())
            WITH CHECK (tenant_id = public.app_current_tenant_id());
        GRANT SELECT, INSERT, UPDATE ON {_SCHEMA}.{name} TO app_user;
        """
    )


def upgrade() -> None:
    op.add_column(
        "waiting_charges",
        sa.Column("held", sa.Numeric(20, 6), nullable=True),
        schema=_SCHEMA,
    )
    op.add_column(
        "waiting_charges",
        sa.Column("held_currency", sa.String(3), nullable=True),
        schema=_SCHEMA,
    )
    _table(
        "credit_pay_backs",
        sa.Column("billing_account_id", sa.Uuid(), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=True),
        sa.Column("payer_name", sa.String(255), nullable=False),
        sa.Column("payer_note", sa.String(40), nullable=False),
        sa.Column("amount", sa.Numeric(20, 6), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("reason", sa.String(200), nullable=False),
        sa.Column("bank_code", sa.String(20), nullable=False),
        sa.Column("number_secret_sealed", sa.Text(), nullable=True),
        sa.Column("number_end", sa.String(4), nullable=False),
        sa.Column("asked_by", sa.String(160), nullable=False),
        sa.Column("asked_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("needs_second", sa.Boolean(), nullable=False),
        sa.Column("approved_by", sa.String(160), nullable=True),
        _moment("approved_at"),
        sa.Column("name_confirmed_why", sa.String(200), nullable=True),
        sa.Column("name_confirmed_by", sa.String(160), nullable=True),
        _moment("cancelled_at"),
        sa.Column("cancelled_why", sa.String(200), nullable=True),
        sa.Column("sent_on", sa.Date(), nullable=True),
    )
    _table(
        "credit_pay_back_lines",
        sa.Column("pay_back_id", sa.Uuid(), nullable=False),
        sa.Column("settlement_id", sa.Uuid(), nullable=False),
        sa.Column("amount", sa.Numeric(20, 6), nullable=False),
        sa.Column("asked_group_id", sa.Uuid(), nullable=False),
    )
    _table(
        "credit_pay_back_sends",
        sa.Column("pay_back_id", sa.Uuid(), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("reference", sa.String(80), nullable=False),
        sa.Column("sent_on", sa.Date(), nullable=False),
        sa.Column("paid_from", sa.String(240), nullable=False),
        sa.Column("sent_by", sa.String(160), nullable=False),
        sa.Column("returned_why", sa.String(200), nullable=True),
        unique=(
            sa.UniqueConstraint(
                "tenant_id",
                "reference",
                name="uq_credit_pay_back_sends_reference",
            ),
        ),
    )


def downgrade() -> None:
    raise RuntimeError("requests to pay money back are never dropped")
