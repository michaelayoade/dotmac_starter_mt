"""Verify the tenant audit trail the customer commands write. No DDL.

Customer commands call `write_audit_event`.

A new revision: `cu_0001` has shipped and stays byte for byte. One prerequisite
per revision (see ticketing's `tk_0003`).

Revision ID: cu_0002_tenant_audit
Revises: cu_0001_customer_accounts
Create Date: 2026-12-19
"""

from __future__ import annotations

from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "cu_0002_tenant_audit"
down_revision = "cu_0001_customer_accounts"
branch_labels = None

REQUIRES = ("tenant_audit_log.v1",)
depends_on = resolve_depends_on(REQUIRES)


def upgrade() -> None:
    """Prove the effect, changing no object or row."""
    require_prerequisites(op.get_bind(), REQUIRES)


def downgrade() -> None:
    """Nothing to undo: ``upgrade`` only verified the provider catalogue."""
