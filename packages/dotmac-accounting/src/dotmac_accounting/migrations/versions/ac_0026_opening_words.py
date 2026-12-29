"""The word "this document is in the opening balance", and the payments that used it.

Revision ID: ac_0026_opening_words
Revises: ac_0025_month_left_open_right
Create Date: 2026-12-27

Two new tables, both read and add only: a word is taken back by a further word
(D-1021). ac_0023 to ac_0025 are taken on other branches; hang this behind
whatever joins first.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "ac_0026_opening_words"
down_revision = "ac_0025_month_left_open_right"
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
    op.execute(f"GRANT SELECT, INSERT ON {where} TO app_user")


def _column(name: str, kind: sa.types.TypeEngine) -> sa.Column:
    return sa.Column(name, kind, nullable=False)


def upgrade() -> None:
    _table(
        "opening_words",
        _column("owner", sa.String(120)),
        _column("document_kind", sa.String(80)),
        _column("document_id", sa.String(255)),
        _column("number", sa.Integer()),
        _column("word", sa.String(12)),
        _column("invoice_day", sa.Date()),
        _column("currency_code", sa.String(3)),
        _column("reason", sa.Text()),
        _column("actor_ref", sa.String(255)),
        _column("said_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint(
            "tenant_id",
            "owner",
            "document_id",
            "number",
            name="uq_opening_words_number",
        ),
        sa.CheckConstraint(
            "word IN ('said', 'taken back')", name="ck_opening_words_word"
        ),
    )
    _table(
        "opening_uses",
        _column("owner", sa.String(120)),
        _column("document_id", sa.String(255)),
        _column("word_number", sa.Integer()),
        _column("payment_owner", sa.String(120)),
        _column("payment_kind", sa.String(80)),
        _column("payment_id", sa.String(255)),
        _column("entry", sa.JSON()),
        sa.UniqueConstraint(
            "tenant_id",
            "owner",
            "document_id",
            "word_number",
            "payment_owner",
            "payment_kind",
            "payment_id",
            name="uq_opening_uses_payment",
        ),
    )


def downgrade() -> None:
    op.drop_table("opening_uses", schema=_SCHEMA)
    op.drop_table("opening_words", schema=_SCHEMA)
