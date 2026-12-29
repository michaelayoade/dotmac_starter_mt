"""Accounts confirmed by hand: a fingerprint, who, why, and whether it stands;
and on each line of a bank file, the confirmation it went in on.

Revision ID: bk_0012_confirmed_accounts
Revises: bk_0011_card_accounts

One new table under forced row-level security and one empty column. No row changes.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "bk_0012_confirmed_accounts"
down_revision = "bk_0011_card_accounts"
branch_labels = None
depends_on = None

_SCHEMA = "mod_banking"
_TABLE = "account_confirmations"


def upgrade() -> None:
    op.create_table(
        _TABLE,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("number_fingerprint", sa.String(64), nullable=False),
        sa.Column("source_kind", sa.String(80), nullable=False),
        sa.Column("payee_name", sa.String(200), nullable=False),
        sa.Column("bank_code", sa.String(40), nullable=False),
        sa.Column("number_end", sa.String(4), nullable=False),
        sa.Column("reason", sa.String(500), nullable=False),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("confirmed_by_id", sa.Uuid(), nullable=False),
        sa.Column("confirmed_by", sa.String(200), nullable=False),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{_TABLE}_tenant_id_id"),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="CASCADE"
        ),
        sa.CheckConstraint(
            "status IN ('standing','withdrawn')", name=f"ck_{_TABLE}_status"
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        f"uq_{_TABLE}_standing",
        _TABLE,
        ["tenant_id", "number_fingerprint"],
        unique=True,
        schema=_SCHEMA,
        postgresql_where=sa.text("status = 'standing'"),
    )
    where = f"{_SCHEMA}.{_TABLE}"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {_TABLE}_tenant_isolation ON {where} "
        "USING (tenant_id = "
        "NULLIF(current_setting('app.current_tenant', true), '')::uuid) "
        "WITH CHECK (tenant_id = "
        "NULLIF(current_setting('app.current_tenant', true), '')::uuid)"
    )
    # withdrawn, never taken out
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON {where} TO app_user")
    op.add_column(
        "bank_file_lines",
        sa.Column("confirmation_id", sa.Uuid(), nullable=True),
        schema=_SCHEMA,
    )
    op.create_foreign_key(
        "fk_bank_file_lines_confirmation",
        "bank_file_lines",
        _TABLE,
        ["tenant_id", "confirmation_id"],
        ["tenant_id", "id"],
        source_schema=_SCHEMA,
        referent_schema=_SCHEMA,
        ondelete="RESTRICT",
    )


def downgrade() -> None:
    op.drop_constraint(
        "fk_bank_file_lines_confirmation", "bank_file_lines", schema=_SCHEMA
    )
    op.drop_column("bank_file_lines", "confirmation_id", schema=_SCHEMA)
    op.drop_table(_TABLE, schema=_SCHEMA)
