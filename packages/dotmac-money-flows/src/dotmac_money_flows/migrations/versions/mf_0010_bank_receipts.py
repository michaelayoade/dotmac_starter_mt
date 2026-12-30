"""A bank line given to a customer: the receipt and its parts.

Revision ID: mf_0010_bank_receipts
Revises: mf_0009_pay_back_bounce
Create Date: 2026-12-27

Two new tables. No row changes.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "mf_0010_bank_receipts"
down_revision = "mf_0009_pay_back_bounce"
branch_labels = None
depends_on = None

_SCHEMA = "mod_mflows"
_RECEIPTS = "bank_receipts"
_PARTS = "bank_receipt_parts"


def _common(table: str) -> list[sa.schema.SchemaItem]:
    return [
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{table}_tenant_id_id"),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name=f"fk_{table}_tenant",
            ondelete="CASCADE",
        ),
    ]


def _isolate(table: str) -> None:
    op.execute(
        f"""
        ALTER TABLE {_SCHEMA}.{table} ENABLE ROW LEVEL SECURITY;
        ALTER TABLE {_SCHEMA}.{table} FORCE ROW LEVEL SECURITY;
        CREATE POLICY {table}_tenant_isolation ON {_SCHEMA}.{table}
            USING (tenant_id = public.app_current_tenant_id())
            WITH CHECK (tenant_id = public.app_current_tenant_id());
        GRANT SELECT, INSERT, UPDATE, DELETE ON {_SCHEMA}.{table} TO app_user;
        """
    )  # nosec B608 -- closed identifiers; no input reaches this DDL


def upgrade() -> None:
    op.create_table(
        _RECEIPTS,
        sa.Column("statement_line_id", sa.Uuid(), nullable=True),
        sa.Column("line_name", sa.String(200), nullable=True),
        sa.Column("billing_account_id", sa.Uuid(), nullable=True),
        sa.Column("currency_code", sa.String(3), nullable=True),
        sa.Column("status", sa.String(7), nullable=False, server_default="draft"),
        sa.Column("decision_id", sa.Uuid(), nullable=True),
        *_common(_RECEIPTS),
        sa.CheckConstraint(
            "currency_code ~ '^[A-Z]{3}$'", name="ck_bank_receipts_currency_code"
        ),
        sa.CheckConstraint(
            "status IN ('draft', 'matched', 'undone')", name="ck_bank_receipts_status"
        ),
        schema=_SCHEMA,
    )
    # one line is one customer's: a second receipt waits until this one is undone
    op.create_index(
        "uq_bank_receipts_line",
        _RECEIPTS,
        ["tenant_id", "statement_line_id"],
        unique=True,
        schema=_SCHEMA,
        postgresql_where=sa.text("status = 'matched'"),
    )
    op.create_table(
        _PARTS,
        sa.Column("receipt_id", sa.Uuid(), nullable=False),
        sa.Column("line_number", sa.Integer(), nullable=False),
        sa.Column("settlement_id", sa.Uuid(), nullable=True),
        sa.Column("amount", sa.Numeric(20, 6), nullable=False),
        sa.Column("note", sa.String(200), nullable=True),
        sa.Column("observation_id", sa.Uuid(), nullable=True),
        sa.Column("made_here", sa.Uuid(), nullable=True),
        *_common(_PARTS),
        sa.ForeignKeyConstraint(
            ["tenant_id", "receipt_id"],
            [f"{_SCHEMA}.{_RECEIPTS}.tenant_id", f"{_SCHEMA}.{_RECEIPTS}.id"],
            name="fk_bank_receipt_parts_receipt_id",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint("amount >= 0", name="ck_bank_receipt_parts_amount"),
        sa.UniqueConstraint(
            "tenant_id",
            "receipt_id",
            "line_number",
            name="uq_bank_receipt_parts_line",
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_bank_receipt_parts_receipt_id",
        _PARTS,
        ["tenant_id", "receipt_id"],
        schema=_SCHEMA,
    )
    for table in (_RECEIPTS, _PARTS):
        _isolate(table)


def downgrade() -> None:
    if op.get_bind().scalar(
        sa.text(f"SELECT EXISTS (SELECT 1 FROM {_SCHEMA}.{_RECEIPTS})")  # noqa: S608
    ):
        raise RuntimeError("cannot downgrade mf_0010: its records exist")
    op.drop_table(_PARTS, schema=_SCHEMA)
    op.drop_table(_RECEIPTS, schema=_SCHEMA)
