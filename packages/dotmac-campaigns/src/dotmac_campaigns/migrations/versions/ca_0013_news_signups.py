"""Sign-ups for news from a public form, and the yes their holders press.

Revision ID: ca_0013_news_signups
Revises: ca_0012_link_page
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "ca_0013_news_signups"
down_revision = "ca_0012_link_page"
branch_labels = None
depends_on = None

_SCHEMA = "mod_campaigns"
_TABLE = "campaign_news_signups"


def _moment(name: str, **more: object) -> sa.Column[object]:
    return sa.Column(name, sa.DateTime(timezone=True), **more)


def _person(column: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["tenant_id", column],
        ["public.parties.tenant_id", "public.parties.id"],
        ondelete="RESTRICT",
        name=f"fk_{_TABLE}_{column}",
    )


def upgrade() -> None:
    op.create_table(
        _TABLE,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        _moment("created_at", nullable=False, server_default=sa.func.now()),
        _moment("updated_at", nullable=False, server_default=sa.func.now()),
        sa.Column("email", sa.String(320), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("outcome", sa.String(9), nullable=False, server_default="waiting"),
        sa.Column("why", sa.String(40), nullable=False),
        sa.Column("words", sa.String(500), nullable=False),
        sa.Column("consent_text", sa.String(2000), nullable=False),
        _moment("asked_at", nullable=True),
        _moment("confirmed_at", nullable=True),
        sa.Column("party_id", sa.Uuid(), nullable=True),
        sa.Column("new_party_id", sa.Uuid(), nullable=True),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name=f"fk_{_TABLE}_tenant",
        ),
        _person("party_id"),
        _person("new_party_id"),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{_TABLE}_tenant_id_id"),
        schema=_SCHEMA,
    )
    op.create_index(
        f"ix_{_TABLE}_email", _TABLE, ["tenant_id", "email"], schema=_SCHEMA
    )
    where = f"{_SCHEMA}.{_TABLE}"
    same = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {_TABLE}_tenant_isolation ON {where} "
        f"USING ({same}) WITH CHECK ({same})"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {where} TO app_user")


def downgrade() -> None:
    op.drop_table(_TABLE, schema=_SCHEMA)
