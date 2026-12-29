"""When this database was put back, and what is known of its numbers. Additive.

`app_restores` holds one row per restore of this database, keyed by the pause's
own mark: the backup's time (empty where unknown), the pause, the confirm, the
highest numbers the restore tool could read from the database it replaced, and
how often this backup has been put back. Written only by the offline
`dotmac-app-key` command as `app_admin`; the application reads it.

A database that is paused for a restore while this step runs (an older release
was put back and upgraded before the confirm) gets its row here, from the mark.
Never restored: the table stays empty.

Revision ID: 0080_app_restores
Revises: 0079_outbox_from_a_file
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0080_app_restores"
down_revision = "0079_outbox_from_a_file"
branch_labels = None
depends_on = None

_TABLE = "public.app_restores"


def upgrade() -> None:
    op.create_table(
        "app_restores",
        sa.Column("mark", sa.String(length=64), nullable=False),
        sa.Column("restored_from", sa.DateTime(timezone=True)),
        sa.Column("restored_until", sa.DateTime(timezone=True), nullable=False),
        sa.Column("confirmed_at", sa.DateTime(timezone=True)),
        sa.Column("numbers", postgresql.JSONB(none_as_null=True)),
        sa.Column("times", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("mark", name="pk_app_restores"),
        schema="public",
    )
    op.create_index(
        "uq_app_restores_one_open",
        "app_restores",
        [sa.text("(confirmed_at IS NULL)")],
        unique=True,
        schema="public",
        postgresql_where=sa.text("confirmed_at IS NULL"),
    )
    op.execute(f"REVOKE ALL ON {_TABLE} FROM PUBLIC, app_user, platform_api;")
    op.execute(f"GRANT SELECT ON {_TABLE} TO app_user, platform_api;")
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {_TABLE} TO app_admin;")
    # The open row of a database paused while this step runs, from its mark
    # ("paused:<pause>:<backup>:<database>", ":p" where nothing was put back).
    op.execute(
        """
        INSERT INTO public.app_restores (mark, restored_from, restored_until, times)
        SELECT DISTINCT database_mark,
            to_timestamp(nullif(split_part(database_mark, ':', 3), ''),
                'YYYYMMDD"T"HH24MISS"Z"')::timestamp AT TIME ZONE 'UTC',
            coalesce(
                to_timestamp(nullif(split_part(database_mark, ':', 2), ''),
                    'YYYYMMDD"T"HH24MISS"Z"')::timestamp AT TIME ZONE 'UTC',
                now()),
            1
        FROM public.app_key_checks
        WHERE status = 'active'
            AND split_part(database_mark, ':', 1) = 'paused'
            AND split_part(database_mark, ':', 5) <> 'p'
        """
    )


def downgrade() -> None:
    # Says when a restore was; without it nothing opens that was shut.
    op.drop_table("app_restores", schema="public")
