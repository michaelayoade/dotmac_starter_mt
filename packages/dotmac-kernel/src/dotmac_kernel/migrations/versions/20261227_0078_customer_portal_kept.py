"""A customers' portal somebody can already sign in to stays open.

The switch now starts shut. An organisation with an active customer sign-in and
no choice of its own gets "open" written, unless the platform says shut; one
that chose keeps its choice. Then the platform's "open", which an earlier start
stored as the default, is removed, so that it no longer answers for the rest.
A setup profile's own default can't be read by a step.

Revision ID: 0078_customer_portal_kept
Revises: 0077_key_for_application
"""

from __future__ import annotations

from dotmac_kernel.migrations.row_security import require_every_organisation

from alembic import op

_PLATFORM = "tenant_id IS NULL AND domain = 'lists' AND key = 'portal_open_customer'"

revision = "0078_customer_portal_kept"
down_revision = "0077_key_for_application"
branch_labels = None
depends_on = None


def upgrade() -> None:
    require_every_organisation("0078 customer portal kept")
    op.execute(
        "INSERT INTO public.domain_settings (id, tenant_id, scope_kind, domain, "  # noqa: S608
        "key, value_type, value_text) "
        "SELECT gen_random_uuid(), tenant_id, 'tenant', 'lists', "
        "'portal_open_customer', 'boolean', 'true' FROM public.portal_accesses "
        "WHERE audience = 'customer' AND is_active AND NOT EXISTS ("
        "SELECT 1 FROM public.domain_settings "
        f"WHERE {_PLATFORM} AND value_text = 'false') "
        "GROUP BY tenant_id ON CONFLICT DO NOTHING"
    )
    op.execute(
        f"DELETE FROM public.domain_settings WHERE {_PLATFORM} "  # noqa: S608
        "AND value_text = 'true'"
    )


def downgrade() -> None:
    """The choice stays: before this step the portal was open without one."""
