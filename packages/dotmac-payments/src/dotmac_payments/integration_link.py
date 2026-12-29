"""Payments with the integrator: what a reference is asked for and about with.
``references`` keeps the rules; only the calls come from here."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from uuid import UUID

from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.modules import ModuleManifest

from dotmac_payments.references_provider import REFERENCES


class _Integrator:
    def parts(self) -> tuple[Any, Any]:
        """The integrator's checks and the payment calls a reference needs."""
        from dotmac_integration import checks
        from dotmac_integration.payments import (
            REFERENCE_STATUS,
            PaymentRefused,
            account_mark,
            account_named,
            connection_facts,
            connection_on,
            reference_connection,
            reference_issued,
            request_reference,
            status_connection,
        )

        return checks, SimpleNamespace(
            REFERENCE_STATUS=REFERENCE_STATUS,
            PaymentRefused=PaymentRefused,
            account_mark=account_mark,
            account_named=account_named,
            connection_facts=connection_facts,
            connection_on=connection_on,
            reference_connection=reference_connection,
            reference_issued=reference_issued,
            request_reference=request_reference,
            status_connection=status_connection,
        )

    def connection(self, db: Any, tenant_id: UUID) -> tuple[UUID, bool | None] | None:
        from dotmac_integration import payments

        return payments.reference_connection(db, tenant_id=tenant_id)


module = ModuleManifest(
    code="payments_integration",
    version="0.1.0",
    joins=("payments", "integration"),
    effects=("none",),
    contributions=(
        Contribution(REFERENCES, Partner("payments_integration", _Integrator())),
    ),
)

__all__ = ["module"]
