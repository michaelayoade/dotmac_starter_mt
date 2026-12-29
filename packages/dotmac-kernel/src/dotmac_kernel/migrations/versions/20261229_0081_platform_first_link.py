"""The server's command for the first administrator may make their password link.

This WIDENS what the ``platform_api`` login may do: ``0054_sessions`` gave
``public.one_time_links`` to ``app_user`` only, and the command that makes the
first administrator runs as ``platform_api``, so on PostgreSQL it could not
finish. Added, and nothing more: SELECT, INSERT, and UPDATE of ``superseded_at``
and ``updated_at`` (an earlier link is put aside when a new one is made). No
DELETE, and no UPDATE of ``used_at``: this login can neither use a link up nor
remove one. Row level security on the table applies to it as before.

Revision ID: 0081_platform_first_link
Revises: 0080_app_restores
"""

from __future__ import annotations

from alembic import op

revision = "0081_platform_first_link"
down_revision = "0080_app_restores"
branch_labels = None
depends_on = None

_TABLE = "public.one_time_links"
_GRANTS = "SELECT, INSERT, UPDATE (superseded_at, updated_at)"


def upgrade() -> None:
    op.execute(f"GRANT {_GRANTS} ON {_TABLE} TO platform_api;")


def downgrade() -> None:
    op.execute(f"REVOKE {_GRANTS} ON {_TABLE} FROM platform_api;")
