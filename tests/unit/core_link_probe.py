"""A made-up link of the made-up modules `seller` and `biller`."""

from __future__ import annotations

from dotmac_kernel.contributions import Follower
from dotmac_kernel.modules import ModuleManifest

BILLED: list[str] = []

module = ModuleManifest(
    code="seller_biller",
    version="1.0.0",
    joins=("seller", "biller"),
    effects=("none",),
    followers=(Follower("seller.sold", BILLED.append),),
)
