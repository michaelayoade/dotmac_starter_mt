"""The books now start from rates entered by hand. A company that has fetched
rates and never chose keeps what it had: "any" is stored for it.

Revision ID: fx_0004_books_source_kept
Revises: fx_0003_who_recorded
"""

from __future__ import annotations

from uuid import uuid4

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "fx_0004_books_source_kept"
down_revision = "fx_0003_who_recorded"
branch_labels = None

REQUIRES = ("tenant_settings.v1",)
depends_on = resolve_depends_on(REQUIRES)

_CHOSEN = (
    "SELECT 1 FROM public.domain_settings WHERE domain = 'fx_policy' "
    "AND key = 'books_source' AND is_active AND "
)
_FETCHED = sa.text(
    "SELECT 1 FROM mod_fx_policy.fx_rate_observations o "
    "JOIN mod_fx_policy.fx_rate_sources s "
    "ON s.tenant_id = o.tenant_id AND s.id = o.source_id "
    "WHERE o.tenant_id = :tenant AND s.code = 'FETCHED' LIMIT 1"
)


def upgrade() -> None:
    bind = op.get_bind()
    require_prerequisites(bind, REQUIRES)
    setting = sa.text(
        "SELECT pg_catalog.set_config('app.current_tenant', :tenant, true)"
    )
    # a choice made for every company stands for each of them
    if bind.execute(sa.text(_CHOSEN + "tenant_id IS NULL")).first() is not None:
        return
    for tenant in bind.scalars(sa.text("SELECT id FROM public.tenants")).all():
        bind.execute(setting, {"tenant": str(tenant)})
        chosen = bind.execute(
            sa.text(_CHOSEN + "tenant_id = :tenant"), {"tenant": tenant}
        ).first()
        if chosen or bind.execute(_FETCHED, {"tenant": tenant}).first() is None:
            continue
        # a choice taken back leaves its row, switched off
        kept = bind.execute(
            sa.text(
                "UPDATE public.domain_settings SET value_text = 'any', "
                "is_active = true WHERE tenant_id = :tenant "
                "AND scope_kind = 'tenant' AND domain = 'fx_policy' "
                "AND key = 'books_source'"
            ),
            {"tenant": tenant},
        )
        if not kept.rowcount:
            bind.execute(
                sa.text(
                    "INSERT INTO public.domain_settings (id, tenant_id, scope_kind, "
                    "domain, key, value_type, value_text) VALUES (:id, :tenant, "
                    "'tenant', 'fx_policy', 'books_source', 'string', 'any')"
                ),
                {"id": uuid4(), "tenant": tenant},
            )
    bind.execute(setting, {"tenant": ""})


def downgrade() -> None:
    """The stored choice stays: the earlier code reads it the same way."""
