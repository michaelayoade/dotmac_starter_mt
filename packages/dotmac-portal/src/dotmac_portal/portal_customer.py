"""The customers' pages of the portal, where the application lists their sign-in.
Switching that sign-in off takes them away."""

from __future__ import annotations

from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.web_surfaces import CUSTOMER

from dotmac_portal.surfaces import surface

module = ModuleManifest(
    code="portal_customer",
    version="0.1.0",
    joins=("portal", "portal_signin_customer"),
    effects=("none",),
    web_surfaces=(surface(CUSTOMER, "customer_portal"),),
)

__all__ = ["module"]
