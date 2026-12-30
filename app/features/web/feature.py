"""Web-portal feature manifest.

`core=False`: the admin dashboard shell is deletable/disable-able
(`mount_features` fault-isolates a broken optional feature instead of
crashing startup, see `dotmac_kernel.features`). With `web` disabled via
`DISABLED_FEATURES=web`, only `GET /admin` (the dashboard shell, this
package's one route, now in `web_routers`) stops mounting — every OTHER
feature's own `/admin/*` screens and every feature's JSON API keep working
unchanged. `DISABLED_FEATURES=web` is a single-feature switch, NOT the
API-only switch (that conflation was finding F1) — for an actual pure-JSON
deployment with no `/admin` surface at all across every feature, set
`WEB_ENABLED=false` instead (`dotmac_kernel.config.Settings.web_enabled`, gates
`mount_features`'s `web_routers` mounting and the `/static` mount in
`app/main.py`). `GET/POST /admin/login` and `POST /admin/logout` are owned by
the `auth` feature (`dotmac_staff_workspace.signin.web`, also in ITS `web_routers` now)
and stay mounted whenever `web_enabled` is True, regardless of
`DISABLED_FEATURES=web` — login/logout are `auth`'s business (a core
feature), not this dashboard shell's.
"""

from dotmac_kernel.features import FeatureManifest, NavItem
from dotmac_kernel.permissions import PermissionSpec

from app.features.web.web import router

feature = FeatureManifest(
    stays_on="the pages of the application",
    name="web",
    web_routers=[router],
    nav=[NavItem("Dashboard", "/admin")],
    permissions=(
        PermissionSpec(
            code="web.portal.staff.access",
            description="Enter the tenant staff administration portal.",
            # The door opens the frame only: every page behind it asks its own.
            default_roles=("admin", "staff"),
            way_in=True,
        ),
    ),
    core=False,
)
