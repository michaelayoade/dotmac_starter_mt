"""The portal: what every application with it has, and the links that bring
the pages of each outside audience where the application lists its sign-in."""

from __future__ import annotations

from typing import Final

from dotmac_kernel.contributions import Ask, ExtensionPoint
from dotmac_kernel.datasets import OWN
from dotmac_kernel.modules import LinkRef, ModuleManifest
from dotmac_kernel.own_pages import OWN_PAGE_POINT, OwnPage
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsGroup,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.web_surfaces import LocalizedText

from dotmac_portal.replies import REPLY_POINT, Reply
from dotmac_portal.settings import OWN_SHOWN
from dotmac_portal.surfaces import surface
from dotmac_portal.words import WORDS

#: Pages of one's own that are no records, which other modules give.
_EXTENSION_POINTS: Final = (
    ExtensionPoint(
        OWN_PAGE_POINT,
        OwnPage,
        asks=(
            Ask("lines", "page", shown="own_right"),
            Ask("mark_read", "save", writes=True, shown="nothing"),
            Ask("ticks", "page", shown="own_right"),
            Ask("save", "save", writes=True, shown="nothing"),
        ),
        shown="own_right",
    ),
    # how a signed-in outsider writes on a record of theirs
    ExtensionPoint(
        REPLY_POINT,
        Reply,
        asks=(
            Ask("save", "save", writes=True, shown="nothing"),
            Ask("sent", "page", shown="own_right"),
            Ask("fetch", "page", shown="own_right"),
        ),
        shown="own_right",
    ),
)

_TITLE: Final = LocalizedText("portal.settings.title", "Portal")
_MANAGE: Final = "portal.manage"

module = ModuleManifest(
    code="portal",
    version="0.1.0a1",
    words=(*WORDS, _TITLE),
    permissions=(
        PermissionSpec(
            code=_MANAGE,
            description="Change what the portal shows.",
            default_roles=("admin",),
        ),
    ),
    setting_domains=(OWN_SHOWN.domain,),
    settings_groups=(SettingsGroup("portal", _TITLE, order=90),),
    settings_pages=(
        SettingsPageSpec(
            code="portal",
            title=_TITLE,
            group="portal",
            fields=(
                SettingsField(OWN_SHOWN.domain, OWN_SHOWN.key, "switch", section="own"),
            ),
            sections=(SettingsSection("own", _TITLE),),
            read=_MANAGE,
            manage=_MANAGE,
        ),
    ),
    extension_points=_EXTENSION_POINTS,
    # staff, for their own records only: on the staff pages
    web_surfaces=(surface(OWN, "staff_admin"),),
    links=(
        LinkRef(
            "dotmac_portal.portal_customer:module",
            ("portal", "portal_signin_customer"),
        ),
        LinkRef(
            "dotmac_portal.portal_reseller:module",
            ("portal", "portal_signin_reseller"),
        ),
        LinkRef(
            "dotmac_portal.portal_installer:module",
            ("portal", "portal_signin_installer"),
        ),
    ),
)
