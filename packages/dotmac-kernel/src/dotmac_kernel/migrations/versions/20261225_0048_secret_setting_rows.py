"""A login that may only read settings sees no secret one.

Restrictive, so it only takes rows away from what the published policies allow.
It trusts the ``is_secret`` mark on the row. A role that may change settings
(``app_user``, ``platform_api``) sees what it saw before; a role that bypasses
row security is not affected. Prerequisite ``tenant_settings_secret_rows.v1``.

Revision ID: 0048_secret_setting_rows
Revises: 0045_platform_typed_claim
"""

from __future__ import annotations

from alembic import op

revision = "0048_secret_setting_rows"
down_revision = "0045_platform_typed_claim"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # `tableoid`, not the table's name: the right asked about is the right on
    # this table, whatever schema or name it is reached by.
    op.execute(
        """
        CREATE POLICY domain_settings_hide_secrets ON public.domain_settings
        AS RESTRICTIVE FOR SELECT
        USING (NOT is_secret
               OR pg_catalog.has_table_privilege(current_user, tableoid, 'UPDATE'))
        """
    )


def downgrade() -> None:
    op.execute("DROP POLICY domain_settings_hide_secrets ON public.domain_settings;")
