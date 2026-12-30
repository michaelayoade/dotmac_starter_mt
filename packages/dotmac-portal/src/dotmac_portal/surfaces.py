"""The pages of one audience of the portal, as a surface to be mounted."""

from __future__ import annotations

from pathlib import Path
from typing import Final

from dotmac_kernel.datasets import OWN
from dotmac_kernel.web_surfaces import (
    STAFF,
    LocalizedText,
    StaticPackage,
    TemplatePackage,
    WebNavItem,
    WebPage,
    WebSurfaceContribution,
)

from dotmac_portal.settings import OWN_SHOWN
from dotmac_portal.web import router_for


def _pages(audience: str) -> tuple[WebPage, ...]:
    """A word has one owner, and each outside portal is its own link."""
    owner = f"portal_{audience}"
    return (
        WebPage("home", LocalizedText(f"{owner}.page.home", "Home")),
        WebPage("records", LocalizedText(f"{owner}.page.records", "My records")),
        WebPage("record", LocalizedText(f"{owner}.page.record", "My record")),
        WebPage("record_file", LocalizedText(f"{owner}.page.record_file", "Download")),
        WebPage("own", LocalizedText(f"{owner}.page.own_page", "My page")),
    )


# The staff pages share a facet with the staff's own, so each title is its own.
_OWN_PAGES: Final = (
    WebPage("home", LocalizedText("portal.page.own", "My records")),
    WebPage("records", LocalizedText("portal.page.own_list", "My records of a kind")),
    WebPage("record", LocalizedText("portal.page.own_record", "One of my records")),
    WebPage("record_file", LocalizedText("portal.page.own_file", "My download")),
)


def surface(audience: str, facet: str) -> WebSurfaceContribution:
    """``audience``'s pages on ``facet``. The templates and static files are
    claimed once, by the staff's own, which the portal always brings; they
    serve every facet."""
    own = audience == OWN
    root = Path(__file__).parent
    return WebSurfaceContribution(
        code=audience,
        facet=facet,
        audience=STAFF if own else audience,
        routers=(router_for(audience),),
        pages=_OWN_PAGES if own else _pages(audience),
        navigation=(
            (
                WebNavItem(
                    code="portal.own",
                    region="primary",
                    label=None,  # the page's title
                    route_name="home",
                    order=5,
                    shown_when=OWN_SHOWN,
                ),
            )
            if own
            else ()
        ),
        fragments=("file",),
        templates=(
            TemplatePackage(namespace="portal", root=root / "templates")
            if own
            else None
        ),
        static_assets=(
            StaticPackage(namespace="portal", root=root / "static") if own else None
        ),
        supported_ui_contract_versions=frozenset({1}),
    )
