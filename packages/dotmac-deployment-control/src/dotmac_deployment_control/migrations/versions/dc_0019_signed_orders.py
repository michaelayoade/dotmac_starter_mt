"""The signature the signer puts on an approved order, and what a server says
about its backups.

A signature is written once. Downgrade refuses while one exists.

Revision ID: dc_0019_signed_orders
Revises: dc_0018_server_enrolments
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "dc_0019_signed_orders"
down_revision = "dc_0018_server_enrolments"
branch_labels = None
depends_on = None

_SCHEMA = "mod_deploy"


def upgrade() -> None:
    for column in (
        sa.Column("signed_payload", sa.Text(), nullable=True),
        sa.Column("signature", sa.String(120), nullable=True),
        sa.Column("signed_at", sa.DateTime(timezone=True), nullable=True),
    ):
        op.add_column("deployments", column, schema=_SCHEMA)
    op.add_column(
        "servers",
        sa.Column("backup_state", postgresql.JSONB(), nullable=True),
        schema=_SCHEMA,
    )
    op.add_column(
        "servers",
        sa.Column("backup_reported_at", sa.DateTime(timezone=True), nullable=True),
        schema=_SCHEMA,
    )
    op.execute(
        """
        CREATE FUNCTION mod_deploy.guard_signature() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog AS $$
        BEGIN
            IF OLD.signature IS NOT NULL AND
               ROW(NEW.signature, NEW.signed_payload, NEW.signed_at)
               IS DISTINCT FROM
               ROW(OLD.signature, OLD.signed_payload, OLD.signed_at) THEN
                RAISE EXCEPTION 'a signed order is not signed again';
            END IF;
            RETURN NEW;
        END $$;
        """
    )
    op.execute(
        "CREATE TRIGGER deployments_signature_guard BEFORE UPDATE ON "
        "mod_deploy.deployments FOR EACH ROW EXECUTE FUNCTION "
        "mod_deploy.guard_signature();"
    )


def downgrade() -> None:
    op.execute("LOCK TABLE mod_deploy.deployments IN ACCESS EXCLUSIVE MODE")
    if (
        op.get_bind()
        .exec_driver_sql(
            "SELECT EXISTS (SELECT 1 FROM mod_deploy.deployments "
            "WHERE signature IS NOT NULL)"
        )
        .scalar_one()
    ):
        raise RuntimeError("dc_0019_signed_orders refuses to discard signatures")
    op.execute("DROP TRIGGER deployments_signature_guard ON mod_deploy.deployments")
    op.execute("DROP FUNCTION mod_deploy.guard_signature()")
    for table, column in (
        ("servers", "backup_reported_at"),
        ("servers", "backup_state"),
        ("deployments", "signed_at"),
        ("deployments", "signature"),
        ("deployments", "signed_payload"),
    ):
        op.drop_column(table, column, schema=_SCHEMA)
