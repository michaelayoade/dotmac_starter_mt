"""Verify the tenant settings the customer screens read. No DDL.

Dates are shown in the tenant's time zone and date format, read through
`settings_resolver.resolve_value`.

A new revision: one prerequisite per revision (see ticketing's `tk_0003`).

Revision ID: cu_0004_tenant_settings
Revises: cu_0003_identity_admin
Create Date: 2026-12-22
"""

from __future__ import annotations

from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "cu_0004_tenant_settings"
down_revision = "cu_0003_identity_admin"
branch_labels = None

REQUIRES = ("tenant_settings.v1",)
depends_on = resolve_depends_on(REQUIRES)


def upgrade() -> None:
    """Prove the effect, changing no object or row."""
    require_prerequisites(op.get_bind(), REQUIRES)


def downgrade() -> None:
    """Nothing to undo: ``upgrade`` only verified the provider catalogue."""
