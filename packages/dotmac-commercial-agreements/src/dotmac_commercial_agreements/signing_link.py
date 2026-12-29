"""Signing an agreement in the customers' portal: there only where that portal
is."""

from __future__ import annotations

from pathlib import Path
from typing import Final

from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.web_surfaces import (
    CUSTOMER,
    LocalizedText,
    TemplatePackage,
    WebPage,
    WebSurfaceContribution,
)

from dotmac_commercial_agreements.web import router

SIGNING_SURFACE: Final = WebSurfaceContribution(
    code="agreement_signing",
    facet="customer_portal",
    audience=CUSTOMER,
    routers=(router,),
    pages=(
        WebPage(
            "agreements",
            LocalizedText("commercial_agreements.page.agreements", "Agreements"),
        ),
        WebPage(
            "agreement_to_sign",
            LocalizedText("commercial_agreements.page.sign", "Sign"),
        ),
    ),
    fragments=("agreement_copy",),
    templates=TemplatePackage(
        namespace="agreement_signing", root=Path(__file__).parent / "templates"
    ),
    supported_ui_contract_versions=frozenset({1}),
)

module = ModuleManifest(
    code="commercial_agreements_signing",
    version="0.1.0",
    joins=("commercial_agreements", "portal_signin_customer"),
    effects=("none",),
    web_surfaces=(SIGNING_SURFACE,),
)

__all__ = ["SIGNING_SURFACE", "module"]
