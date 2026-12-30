"""An organisation's checks of values: what was asked and what came of it.

One table under forced row security. It never holds the number asked about: the
last four, a keyed fingerprint, and the question sealed to the app key until it
is answered. NEW RIGHTS: ``app_user`` gets SELECT and INSERT, and UPDATE only of
the answer and confirmation columns; no DELETE. Going back is refused while a
row exists.

Revision ID: ig_0026_value_checks
Revises: ig_0025_flow_pause
Create Date: 2026-12-26
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "ig_0026_value_checks"
down_revision = "ig_0025_flow_pause"
branch_labels = None
depends_on = None

_SCHEMA = "mod_intg"
_TABLE = "tenant_value_checks"
_WORKING = "status, code, answer, sealed_value, answered_at, confirmed_by, confirmed_at"


def _text(name: str, length: int, *, null: bool = False) -> sa.Column[str]:
    return sa.Column(name, sa.String(length), nullable=null)


def upgrade() -> None:
    op.create_table(
        _TABLE,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        _text("capability_id", 160),
        _text("record_type", 120),
        _text("record_id", 120),
        _text("field", 120),
        _text("last_four", 4),
        _text("fingerprint", 64),
        sa.Column("installation_id", sa.Uuid(), nullable=True),
        _text("provider", 80, null=True),
        _text("status", 16),
        _text("code", 80, null=True),
        sa.Column("answer", postgresql.JSONB(), nullable=True),
        sa.Column("sealed_value", sa.Text(), nullable=True),
        sa.Column("asked_by", sa.Uuid(), nullable=False),
        sa.Column("asked_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("answered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("consent_on", sa.Date(), nullable=True),
        _text("consent_how", 200, null=True),
        sa.Column("confirmed_by", sa.Uuid(), nullable=True),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name=f"fk_{_TABLE}_tenant",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "installation_id"],
            [
                f"{_SCHEMA}.tenant_connector_installations.tenant_id",
                f"{_SCHEMA}.tenant_connector_installations.id",
            ],
            name=f"fk_{_TABLE}_installation",
        ),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{_TABLE}_id"),
        sa.CheckConstraint(
            "status IN ('waiting', 'fits', 'differs', 'not_found', 'not_checked', "
            "'answered')",
            name=f"ck_{_TABLE}_status",
        ),
        sa.CheckConstraint(
            "status = 'waiting' OR sealed_value IS NULL",
            name=f"ck_{_TABLE}_erased",
        ),
        sa.CheckConstraint(
            "(confirmed_by IS NULL) = (confirmed_at IS NULL) "
            "AND (confirmed_at IS NULL OR status = 'differs')",
            name=f"ck_{_TABLE}_confirmed",
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        f"ix_{_TABLE}_record",
        _TABLE,
        ["tenant_id", "record_type", "record_id", "field", "asked_at"],
        schema=_SCHEMA,
    )
    op.create_index(
        f"ix_{_TABLE}_asker",
        _TABLE,
        ["tenant_id", "asked_by", "asked_at"],
        schema=_SCHEMA,
    )
    op.execute(
        "CREATE TRIGGER app_key_guard BEFORE INSERT OR UPDATE ON "
        f"{_SCHEMA}.{_TABLE} "
        "FOR EACH ROW EXECUTE FUNCTION public.app_key_guard('sealed_value');"
    )
    op.execute(f"ALTER TABLE {_SCHEMA}.{_TABLE} ENABLE ROW LEVEL SECURITY;")
    op.execute(f"ALTER TABLE {_SCHEMA}.{_TABLE} FORCE ROW LEVEL SECURITY;")
    op.execute(
        f"""
        CREATE POLICY {_TABLE}_tenant_isolation ON {_SCHEMA}.{_TABLE}
            USING (tenant_id = public.app_current_tenant_id())
            WITH CHECK (tenant_id = public.app_current_tenant_id());
        """
    )
    for role in ("PUBLIC", "platform_api", "app_user"):
        op.execute(f"REVOKE ALL ON {_SCHEMA}.{_TABLE} FROM {role};")
    op.execute(
        f"GRANT SELECT, INSERT, UPDATE ({_WORKING}) ON {_SCHEMA}.{_TABLE} TO app_user;"
    )
    op.execute(
        f"GRANT SELECT, INSERT, UPDATE, DELETE ON {_SCHEMA}.{_TABLE} TO app_admin;"
    )


def downgrade() -> None:
    op.execute(
        """
        DO $$
        BEGIN
            ALTER TABLE mod_intg.tenant_value_checks NO FORCE ROW LEVEL SECURITY;
            IF EXISTS (SELECT 1 FROM mod_intg.tenant_value_checks) THEN
                RAISE EXCEPTION 'ig_0026 downgrade refuses while checks exist';
            END IF;
        END $$;
        """
    )
    op.drop_table(_TABLE, schema=_SCHEMA)
