"""RBAC feature manifest: the `audit` setting domain only.

Role and grant administration moved to `dotmac-staff-workspace`, and the audit
trail is read in the shared history (`dotmac_settings_admin.history`,
`/admin/history`, `audit_history.read`). Nothing here serves a route.
"""

from dotmac_kernel.features import FeatureManifest

feature = FeatureManifest(
    stays_on="who may do what",
    # Declares the `audit` setting domain: a declaration follows its owner
    # (ADR-0008).
    setting_domains=("audit",),
    name="rbac",
    audit_actions=[],
)
