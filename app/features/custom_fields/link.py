"""A person's extra field values, with the party module.

Reading and changing them asks ``party.see_all``, which that module declares,
and the change asks ``parties.party.change`` too."""

from dotmac_kernel.modules import ModuleManifest

from app.features.custom_fields.router import person_router
from app.features.custom_fields.web import person_router as person_web_router

module = ModuleManifest(
    code="custom_fields_people",
    version="0.1.0",
    contract_version=1,
    joins=("custom_fields", "parties", "party"),
    effects=("none",),
    api_routers=(person_router,),
    web_routers=(person_web_router,),
)
