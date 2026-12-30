"""The company has one country, a setting of its own. Where an organisation's
active tax jurisdictions name one country and no other, it becomes that setting;
where they name several, nothing is chosen.

Revision ID: tx_0014_company_country
Revises: tx_0013_treatments
"""

from __future__ import annotations

from dotmac_kernel.migrations.row_security import require_every_organisation

from alembic import op

revision = "tx_0014_company_country"
down_revision = "tx_0013_treatments"
branch_labels = None
depends_on = None


def upgrade() -> None:
    require_every_organisation("tx_0014")
    op.execute(
        "INSERT INTO public.domain_settings (id, tenant_id, scope_kind, domain, "
        "key, value_type, value_text) "
        "SELECT gen_random_uuid(), tenant_id, 'tenant', 'display', 'country', "
        "'string', min(upper(country_code)) FROM mod_tax.tax_jurisdictions "
        "WHERE status = 'active' GROUP BY tenant_id "
        "HAVING count(DISTINCT upper(country_code)) = 1 "
        "AND min(upper(country_code)) ~ '^[A-Z][A-Z]$' "
        "ON CONFLICT DO NOTHING"
    )


def downgrade() -> None:
    """The setting stays: the earlier code does not read it."""
