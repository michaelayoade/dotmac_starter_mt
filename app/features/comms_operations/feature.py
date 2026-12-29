"""Comms operations feature manifest (K-7: the delivery receipts page).

Declares and OWNS one permission (read the receipts) and the whole
`comms_operations.` permission namespace. The list of blocked addresses, and
lifting a block, belong to `dotmac-template-studio`.
"""

from dotmac_kernel.features import FeatureManifest, NavItem
from dotmac_kernel.permissions import PermissionSpec

from app.features.comms_operations.web import router as web_router

feature = FeatureManifest(
    name="comms_operations",
    web_routers=[web_router],
    nav=[NavItem("Delivery receipts", "/admin/comms/receipts")],
    permissions=[
        PermissionSpec(
            code="comms_operations.receipts.read",
            description="Read the delivery receipts recorded for an address.",
        ),
    ],
)
