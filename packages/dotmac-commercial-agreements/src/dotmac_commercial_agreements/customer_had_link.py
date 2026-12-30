"""What an account nobody used is asked about here before it is closed. Runs
exactly when commercial agreements and customers run."""

from __future__ import annotations

from dotmac_customers.standing import EVER_HAD_POINT, Named
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.modules import ModuleManifest

from dotmac_commercial_agreements.contract_models import CustomerContract
from dotmac_commercial_agreements.signature_models import SignedAgreement

module = ModuleManifest(
    code="commercial_agreements_customers_had",
    version="0.1.0",
    joins=("commercial_agreements", "customers"),
    effects=("none",),
    contributions=(
        Contribution(
            EVER_HAD_POINT,
            Partner(
                "commercial_agreements.signed",
                Named(
                    "Contracts and signed agreements",
                    CustomerContract.customer_id,
                    SignedAgreement.customer_ref,
                ),
            ),
        ),
    ),
)

__all__ = ["module"]
