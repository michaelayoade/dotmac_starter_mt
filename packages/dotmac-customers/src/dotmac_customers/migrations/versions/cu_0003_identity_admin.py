"""Verify the identity administration the customer commands call. No DDL.

Creating a customer creates its person through `identity_admin.create_person`.

A new revision: `cu_0001` has shipped and stays byte for byte. One prerequisite
per revision (see ticketing's `tk_0003`).

Revision ID: cu_0003_identity_admin
Revises: cu_0002_tenant_audit
Create Date: 2026-12-19
"""

from __future__ import annotations

from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "cu_0003_identity_admin"
down_revision = "cu_0002_tenant_audit"
branch_labels = None

REQUIRES = ("identity_admin.v1",)
depends_on = resolve_depends_on(REQUIRES)


def upgrade() -> None:
    """Prove the effect, changing no object or row."""
    require_prerequisites(op.get_bind(), REQUIRES)


def downgrade() -> None:
    """Nothing to undo: ``upgrade`` only verified the provider catalogue."""
