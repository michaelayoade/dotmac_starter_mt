"""Support flows with Customers: the person behind a ticket's account."""

from __future__ import annotations

from dotmac_customers import party_of
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.modules import ModuleManifest

from dotmac_support_flows.account import ACCOUNT_PERSON

module = ModuleManifest(
    code="support_flows_customers",
    version="0.1.0",
    joins=("support_flows", "customers"),
    effects=("none",),
    contributions=(
        Contribution(ACCOUNT_PERSON, Partner("support_flows_customers", party_of)),
    ),
)

__all__ = ["module"]
