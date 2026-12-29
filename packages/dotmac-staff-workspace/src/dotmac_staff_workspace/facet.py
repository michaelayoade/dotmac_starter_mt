"""The staff side of an application that has no facet of its own: where it is
mounted, who signs in there and with what.

An application that wants other pages, cookies or a door right of its own writes
its own `WebFacetMount` and binding instead; nothing here is applied by itself.
"""

from __future__ import annotations

from typing import Final

from dotmac_kernel.web_deps import TENANT_COOKIE_AUTHENTICATION
from dotmac_kernel.web_surfaces import (
    AuthenticationProfileBinding,
    BrowserSecurityPlane,
    BrowserSessionPolicy,
    NavigationRegion,
    TemplateRef,
    WebFacetMount,
    WebRouteRef,
)

_PROFILE: Final = "tenant_staff_session"
_OWNER: Final = "staff_workspace"

STAFF_SESSION: Final = AuthenticationProfileBinding(
    code=_PROFILE,
    provider=TENANT_COOKIE_AUTHENTICATION,
    session=BrowserSessionPolicy(cookie_name="access_token", cookie_path="/"),
    security_plane=BrowserSecurityPlane.TENANT,
)


def staff_facet(*, url_prefix: str = "/admin") -> WebFacetMount:
    """The `staff_admin` facet on this module's own sign-in and home. The door
    is the right to open the workspace, which Staff holds."""

    def signin(route: str) -> WebRouteRef:
        return WebRouteRef(_OWNER, "signin", route)

    return WebFacetMount(
        code="staff_admin",
        url_prefix=url_prefix,
        # Jinja template declaration, not subprocess shell execution.
        shell=TemplateRef("layouts/admin.html"),  # nosec B604
        authentication_profile=_PROFILE,
        admission_permission="staff_workspace.access",
        navigation_regions=(NavigationRegion("primary"),),
        entry_routes=(
            signin("login_page"),
            signin("login_submit"),
            signin("logout"),
        ),
        login_route=signin("login_page"),
        landing_route=WebRouteRef(_OWNER, "staff", "home"),
        logout_route=signin("logout"),
    )


__all__ = ["STAFF_SESSION", "staff_facet"]
