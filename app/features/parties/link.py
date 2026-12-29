"""The pages of all persons and companies, with the party module.

Reading them asks ``party.see_all``, which that module declares."""

from dotmac_kernel.features import NavItem
from dotmac_kernel.modules import ModuleManifest

from app.features.parties.router import router
from app.features.parties.web import router as web_router

module = ModuleManifest(
    code="parties_pages",
    version="0.1.0",
    contract_version=1,
    joins=("parties", "party"),
    effects=("none",),
    api_routers=(router,),
    web_routers=(web_router,),
    nav=(NavItem("People", "/admin/parties"),),
)
