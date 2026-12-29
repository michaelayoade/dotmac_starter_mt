"""The definitions of sites's records. Its commands write them; this says
what each is and how it ends. An empty part is not said yet, for its owner."""

from __future__ import annotations

from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    Lifecycle,
    existing,
    kept,
    kind,
    text,
)
from dotmac_kernel.permissions import PermissionSpec

from dotmac_sites.models import Site

#: Rights these definitions need that the module had not declared.
RIGHTS = (
    PermissionSpec("sites.site.read", "See sites.", ("admin",)),
    PermissionSpec("sites.site.change", "Change sites.", ("admin",)),
)

existing(
    Site,
    kind(
        "website_site",
        "Site",
        read="sites.site.read",
        change="sites.site.change",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="name",
        ends=kept("Ends by being archived; what was published stays."),
    ),
    name=text("Name", 200),
)
