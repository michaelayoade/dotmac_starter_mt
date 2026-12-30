"""The definitions of document rendering's records. Its commands write them; this says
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
from dotmac_kernel.permissions import PermissionSpec

from dotmac_document_rendering.models import IssuedDocument

#: Rights these definitions need that the module had not declared.
RIGHTS = (
    PermissionSpec(
        "document_rendering.issued.change",
        "Change issued document records.",
        ("admin",),
    ),
)

# History off: not switched on until it asks the record's own right
# (D-493); today's writers are not changed.
audited(record=False)(IssuedDocument)
existing(
    IssuedDocument,
    kind(
        "issued_document",
        "Issued document",
        read="document_rendering.issued.read",
        change="document_rendering.issued.change",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="number",
        ends=kept("An issued document is never removed."),
        made_by=(
            "document_rendering.issued.write_letter",
            "dotmac_document_rendering.register:_save",
        ),
    ),
    number=text("Number", 128),
)
