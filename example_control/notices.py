"""Every operator hears of every signed order, through the control company's own
mail connection. An approval nobody gave is noticed at once."""

from __future__ import annotations

from dotmac_deployment_control.service import SignedSummary
from dotmac_kernel.delivery_dispatch import create_dispatch
from dotmac_kernel.models_platform import PlatformAdmin
from dotmac_kernel.session_runtime import resolve_database_runtime
from dotmac_kernel.tenancy import resolve_single_tenant
from sqlalchemy import select


def tell_operators(summary: SignedSummary) -> None:
    runtime = resolve_database_runtime()
    with runtime.platform_session() as db:
        operators = db.execute(
            select(PlatformAdmin.id, PlatformAdmin.email).where(
                PlatformAdmin.is_active.is_(True)
            )
        ).all()
    tenant = resolve_single_tenant()
    with runtime.tenant_session(tenant.id) as db:
        for admin_id, email in operators:
            create_dispatch(
                db,
                tenant.id,
                idempotency_key=f"deployment-signed:{summary.id}:{admin_id}",
                on_conflict="return_existing",
                channel="email",
                category="security",
                address=email,
                template_provenance="deployment:signed-order",
                subject=f"Signed: {summary.operation} on {summary.target}",
                text=summary.text(),
            )
