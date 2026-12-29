"""What an operator asked for and the signer has yet to sign.

Platform plane. `platform_api` cannot delete; `app_user` reaches nothing.
Downgrade refuses while a row exists.

Revision ID: li_0002_licence_requests
Revises: li_0001_licensing
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "li_0002_licence_requests"
down_revision = "li_0001_licensing"
branch_labels = None
depends_on = None

_SCHEMA = "mod_licensing"


def upgrade() -> None:
    op.create_table(
        "licence_requests",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("allocation_ref", sa.String(200), nullable=True),
        sa.Column("licence_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("terms", postgresql.JSONB(), nullable=False),
        sa.Column("requested_by", sa.String(200), nullable=False),
        sa.Column(
            "requested_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("done_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("failure", sa.String(200), nullable=True),
        sa.CheckConstraint(
            "kind IN ('issue', 'revoke')", name="ck_licence_requests_kind"
        ),
        schema=_SCHEMA,
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE ON mod_licensing.licence_requests "
        "TO platform_api;"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE ON mod_licensing.licence_requests TO app_admin;"
    )
    op.execute("REVOKE ALL ON mod_licensing.licence_requests FROM app_user;")


def downgrade() -> None:
    op.execute("LOCK TABLE mod_licensing.licence_requests IN ACCESS EXCLUSIVE MODE")
    if (
        op.get_bind()
        .exec_driver_sql("SELECT EXISTS (SELECT 1 FROM mod_licensing.licence_requests)")
        .scalar_one()
    ):
        raise RuntimeError("li_0002_licence_requests refuses to discard requests")
    op.drop_table("licence_requests", schema=_SCHEMA)
