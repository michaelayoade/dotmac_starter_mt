"""Verify the at-most-once ledger the ticket commands spend. No DDL.

Ticket commands call `execute_once`, which writes `public.idempotency_records`.

A new revision, not an edit: ticketing's earlier revisions are history. One
prerequisite per revision, so the dependency on a kernel provider revision never
mixes a head with its ancestor (Alembic's merge path cannot take that).

Revision ID: tk_0003_idempotency_ledger
Revises: tk_0002_ticket_core
Create Date: 2026-12-19
"""

from __future__ import annotations

from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.planes import ModulePlane, selected_module_planes
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "tk_0003_idempotency_ledger"
down_revision = "tk_0002_ticket_core"
branch_labels = None

MODULE_CODE = "ticketing"
COMMON_REQUIRES: tuple[str, ...] = ()
TENANT_REQUIRES = ("idempotency_ledger.v1",)
PLATFORM_REQUIRES: tuple[str, ...] = ()
REQUIRES = COMMON_REQUIRES + TENANT_REQUIRES + PLATFORM_REQUIRES

depends_on = resolve_depends_on(
    COMMON_REQUIRES,
    module=MODULE_CODE,
    tenant=TENANT_REQUIRES,
    platform=PLATFORM_REQUIRES,
)


def upgrade() -> None:
    """Prove the effect for the tenant plane, changing no object or row."""
    if ModulePlane.TENANT in selected_module_planes(MODULE_CODE):
        require_prerequisites(op.get_bind(), TENANT_REQUIRES)


def downgrade() -> None:
    """Nothing to undo: ``upgrade`` only verified the provider catalogue."""
