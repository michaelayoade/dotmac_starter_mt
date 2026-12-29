"""Installable tenant-plane media-observations module declaration."""

from dotmac_kernel.contributions import (
    Ask,
    Contribution,
    ExtensionPoint,
    LetsSee,
    Partner,
)
from dotmac_kernel.doctype_resource import module_manifest
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.prerequisites import (
    MODULE_DATABASE_ROLES_V1,
    TENANT_SCOPE_CATALOG_V1,
)

from dotmac_media_observations import details as _details  # noqa: F401
from dotmac_media_observations import record_kinds as _record_kinds
from dotmac_media_observations.adverts import (
    ADVERT,
    LINK_POINT,
    READ,
    SOURCE,
    SPEND,
)
from dotmac_media_observations.models import TENANT_TABLES
from dotmac_media_observations.received import receive

module = module_manifest(
    ADVERT,
    code="media_observations",
    version="0.2.0a1",
    core=False,
    short_code="mediaobs",
    migration_prefix="mo",
    migration_branch="media_observations",
    tables=TENANT_TABLES,
    requires=(TENANT_SCOPE_CATALOG_V1.name, MODULE_DATABASE_ROLES_V1.name),
    works_with=("campaigns", "integration"),
    contributions=(
        Contribution(
            "campaigns.adverts",
            Partner("media", SOURCE),
            lets_see=LetsSee(
                (
                    "media_observations.advert.name",
                    "media_observations.advert.node_code",
                    "media_observations.advert.source_system",
                    "media_observations.advert.external_account_ref",
                    "media_observations.advert.entity_ref",
                ),
                "Who runs a campaign picks its adverts, and the campaign keeps them.",
                kept=True,
            ),
        ),
        # what a connection read of a network's adverts is kept here
        Contribution("integration.adverts", Partner("media", receive)),
    ),
    extension_points=(
        ExtensionPoint(
            LINK_POINT, Partner, asks=(Ask("linked", when="page", shown="own_right"),)
        ),
    ),
    permissions=(
        *_record_kinds.RIGHTS,
        PermissionSpec(
            READ,
            "See the adverts and figures the networks reported.",
            default_roles=("admin", "supervisor"),
        ),
        PermissionSpec(
            SPEND,
            "See what the networks say was spent.",
            default_roles=("admin",),
            opens=(READ,),
        ),
    ),
)

__all__ = ["module"]
