"""Sales with everything: order money, quote PDFs and public forms."""

from dotmac_kernel.doctype_resource import module_manifest
from dotmac_kernel.modules import ModuleManifest

from dotmac_sales.billed import DECLARED_WITH_MONEY, PAYMENT
from dotmac_sales.intake import ALL_RESOURCES
from dotmac_sales.papers import with_papers
from dotmac_sales.public_intake import with_public_forms

module: ModuleManifest = module_manifest(
    *ALL_RESOURCES,
    PAYMENT,
    **with_public_forms(with_papers(DECLARED_WITH_MONEY)),
)

__all__ = ["module"]
