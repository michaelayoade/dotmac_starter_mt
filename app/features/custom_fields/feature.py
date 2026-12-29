"""Custom fields feature manifest.

The definitions model (`CustomFieldDefinition`) and the entity `registry.py`
landed in Task 8; the JSON router landed in Task 10 (definitions + values
routes, both under router-level `require_tenant` — see `router.py`). Task 7
(phase 2b) adds the admin HTMX surface (`web.py`) — definitions list/create/
edit/deactivate under `/admin/custom-fields`, plus the `/admin/custom-fields/
party/{party_id}/values-panel` fragment route the parties feature's detail
page lazy-loads (cross-feature UI composition via a browser-side `hx-get`,
not a Python import — see `web.py`'s module docstring).
"""

from dotmac_kernel.capabilities import CapabilitySpec
from dotmac_kernel.features import FeatureManifest, NavItem
from dotmac_kernel.modules import LinkRef
from dotmac_kernel.permissions import PermissionSpec

from app.features.custom_fields import record_kinds as _record_kinds  # noqa: F401
from app.features.custom_fields.router import router
from app.features.custom_fields.web import router as web_router

feature = FeatureManifest(
    name="custom_fields",
    routers=[router],
    web_routers=[web_router],
    # A person's values are that person's record, asked with the party module's
    # right: those routes are there only with it.
    links=[
        LinkRef(
            "app.features.custom_fields.link:module",
            ("custom_fields", "parties", "party"),
        )
    ],
    job_package="app.features.custom_fields",
    permissions=(
        PermissionSpec(
            code="custom_fields.manage",
            description="Define own fields and read and set their values.",
        ),
    ),
    nav=[NavItem("Custom Fields", "/admin/custom-fields")],
    # WS1: this module's licensable capability code (referenced by entitlement
    # grants / licences, e.g. the WS8 receiver in app/features/licensing —
    # declared here because a capability code may never be invented outside
    # its owning module's manifest). ENFORCED where a new definition is made
    # (both routers); reading and what is there never ask it.
    #
    # `default_granted=True` — the reference assembly ships custom fields as a
    # bundled feature, so a newly provisioned tenant has it, matching what
    # migration a004 gave every tenant that predates enforcement. A deployment
    # that SELLS custom fields flips this to False; nothing else changes.
    # This feature declares the `custom_fields` setting DOMAIN because it now
    # owns the spec in that domain (`spec.py`). A declaration follows its
    # declarations' owner — ADR-0008.
    setting_domains=("custom_fields",),
    capabilities=(
        CapabilitySpec(
            code="custom_fields.use",
            description="Define and use custom fields on registered entities.",
            default_granted=True,
        ),
    ),
)
