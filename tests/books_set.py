"""What Dotmac Books is made of, written out: a module that comes or goes there
changes this file with it. ``test_applications`` asks the list for it, the walks
of Books what is loaded in their process."""

from __future__ import annotations

from typing import Final

#: Phase 1: the ledger, and what every application begins with.
MODULES: Final = frozenset(
    {
        "accounting",
        "audit_history",
        "brand_profiles",
        "durable_timers",
        "files",
        "numbering",
        "records",
        "settings_admin",
        "staff_workspace",
    }
)
#: The one link that starts by itself: a file goes to the recycle bin.
LINKS: Final = frozenset({"files_bin"})
#: Not even the code of another module is loaded, so nothing of it can be shown
#: or run.
PACKAGES: Final = frozenset(
    {
        "dotmac_accounting",
        "dotmac_brand_profiles",
        "dotmac_durable_timers",
        "dotmac_files",
        "dotmac_kernel",
        "dotmac_numbering",
        "dotmac_records",
        "dotmac_settings_admin",
        "dotmac_staff_workspace",
        "dotmac_ui",
    }
)
