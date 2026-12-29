"""The definitions of imports's records. Its commands write them; this says
what each is. An empty part is not said yet, for its owner."""

from __future__ import annotations

from dotmac_kernel.audit_columns import audited
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    Lifecycle,
    existing,
    kept,
    kind,
    text,
)

from dotmac_imports.models import ImportMatching, ImportRun

# History off: not switched on until it asks the record's own right
# (D-493); today's writers are not changed.
audited(record=False)(ImportMatching)
existing(
    ImportMatching,
    kind(
        "import_matching",
        "Heading matching",
        read="imports.settings.read",
        change="imports.settings.manage",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="kind",
        ends=kept("Remembered by the system and written over by the next one."),
        made_by=("dotmac_imports.matching:remember",),
    ),
    kind=text("Kind", 60),
)

existing(
    ImportRun,
    kind(
        "import_run",
        "Import run",
        read="imports.runs.see_all",
        change="imports.settings.manage",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="kind",
        ends=kept("What was imported, and by whom."),
        made_by=(
            "dotmac_imports.service:create_dry_run",
            "dotmac_imports.service:promote",
        ),
    ),
    kind=text("Kind", 60),
)
