"""The definitions of documents's records. Its commands write them; this says
what each is and how it ends. An empty part is not said yet, for its owner."""

from __future__ import annotations

from dotmac_kernel.audit_columns import audited
from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    Lifecycle,
    day,
    existing,
    kept,
    kind,
    text,
)
from dotmac_kernel.permissions import PermissionSpec

from dotmac_documents.models import Document, DocumentLibrary, DocumentTypeVersion

#: Rights these definitions need that the module had not declared.
RIGHTS = (
    PermissionSpec(
        "documents.library.read", "See document library records.", ("admin",)
    ),
    PermissionSpec(
        "documents.library.change", "Change document library records.", ("admin",)
    ),
    PermissionSpec("documents.type.read", "See document type records.", ("admin",)),
    PermissionSpec(
        "documents.type.change", "Change document type records.", ("admin",)
    ),
    PermissionSpec("documents.document.read", "See document records.", ("admin",)),
    PermissionSpec("documents.document.change", "Change document records.", ("admin",)),
)

existing(
    DocumentLibrary,
    kind(
        "document_library",
        "Document library",
        read="documents.library.read",
        change="documents.library.change",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="name",
        screen_only="who sees one is decided record by record",
        ends="retired_on",
    ),
    name=text("Name", 200, uses=Use.LIST | Use.SEARCH),
    retired_on=day("Retired on", uses=Use.LIST | Use.FILTER),
)

existing(
    DocumentTypeVersion,
    kind(
        "document_type",
        "Document type",
        read="documents.type.read",
        change="documents.type.change",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="type_code",
        fixed="a published version is never changed",
        screen_only="who sees one is decided record by record",
        ends=kept("A published version stays; documents were made under it."),
    ),
    type_code=text("Type code", 80),
)

# No change history: it would show this to anyone who reads the history,
# with or without the right to read the record. It wasn't recorded before.
audited(record=False)(Document)
existing(
    Document,
    kind(
        "managed_document",
        "Document",
        read="documents.document.read",
        change="documents.document.change",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="title",
        screen_only="who sees one is decided record by record",
        ends=kept("Ends by being withdrawn or archived; it stays."),
    ),
    title=text("Title", 300),
)
