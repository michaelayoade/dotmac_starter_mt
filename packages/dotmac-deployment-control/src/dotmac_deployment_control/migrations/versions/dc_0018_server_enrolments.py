"""The server that is being added: a one-time code, then the key it presented.

Platform plane. `platform_api` cannot delete; `app_user` reaches nothing.
Downgrade refuses while a row exists.

Revision ID: dc_0018_server_enrolments
Revises: dc_0017_servers_deployments
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "dc_0018_server_enrolments"
down_revision = "dc_0017_servers_deployments"
branch_labels = None
depends_on = None

_SCHEMA = "mod_deploy"


def upgrade() -> None:
    op.create_table(
        "server_enrolments",
        sa.Column("server_id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("code_hash", sa.String(64), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("public_key", sa.String(512), nullable=True),
        sa.ForeignKeyConstraint(
            ["server_id"], [f"{_SCHEMA}.servers.id"], ondelete="RESTRICT"
        ),
        sa.UniqueConstraint("code_hash", name="uq_server_enrolments_code"),
        schema=_SCHEMA,
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE ON mod_deploy.server_enrolments "
        "TO platform_api;"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE ON mod_deploy.server_enrolments TO app_admin;"
    )
    op.execute("REVOKE ALL ON mod_deploy.server_enrolments FROM app_user;")


def downgrade() -> None:
    op.execute("LOCK TABLE mod_deploy.server_enrolments IN ACCESS EXCLUSIVE MODE")
    if (
        op.get_bind()
        .exec_driver_sql("SELECT EXISTS (SELECT 1 FROM mod_deploy.server_enrolments)")
        .scalar_one()
    ):
        raise RuntimeError(
            "dc_0018_server_enrolments refuses to discard enrolment history"
        )
    op.drop_table("server_enrolments", schema=_SCHEMA)
