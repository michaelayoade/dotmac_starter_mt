"""The link between referrals and sales: a code typed on a lead form reaches
Referrals, and staff are told of one that is not good. Runs exactly when both
run."""

from __future__ import annotations

from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.modules import ModuleManifest

from dotmac_referrals.definitions import capture_by_code, code_good

module = ModuleManifest(
    code="referrals_sales",
    version="0.1.0",
    joins=("referrals", "sales"),
    effects=("none",),
    contributions=(
        Contribution("sales.referral_capture", Partner("referrals", capture_by_code)),
        Contribution("sales.referral_good", Partner("referrals", code_good)),
    ),
)

__all__ = ["module"]
