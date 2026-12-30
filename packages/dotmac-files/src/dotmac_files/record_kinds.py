"""The definitions of files's records. Its commands write them; this says
what each is. An empty part is not said yet, for its owner."""

from __future__ import annotations

from dotmac_kernel.audit_columns import audited
from dotmac_kernel.doctype import (
    BIN,
    EVERYONE_WITH_THE_RIGHT,
    Lifecycle,
    existing,
    kind,
    reference,
    removed_only,
    text,
)
from dotmac_kernel.permissions import PermissionSpec

from dotmac_files.models import TenantFilePlace, TenantStoredFile

#: Rights these definitions need that the module had not declared.
RIGHTS = (
    PermissionSpec("files.stored_file.read", "See stored file records.", ("admin",)),
    PermissionSpec(
        "files.stored_file.change", "Change stored file records.", ("admin",)
    ),
)

# History off: not switched on until it asks the record's own right
# (D-493); today's writers are not changed.
audited(record=False)(TenantStoredFile)
existing(
    TenantStoredFile,
    kind(
        "stored_file",
        "Stored file",
        read="files.stored_file.read",
        change="files.stored_file.change",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="original_filename",
        ends=BIN,
        made_by=("dotmac_files.service:_new_stored_file",),
    ),
    original_filename=text("Original filename", 255),
)

# Where a connected bucket's bytes lie. No page and no form: the storage writes
# it with the file and takes it away once the bytes are deleted.
existing(
    TenantFilePlace,
    kind(
        "file_place",
        "File place",
        read="files.stored_file.read",
        change="files.stored_file.change",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="storage_key",
        ends=removed_only("its bytes are deleted"),
        made_by=("dotmac_files.connected_link:_Places.keep",),
    ),
    storage_key=text("Storage key", 500),
    connection_id=reference(
        "Connection", why="the connection that holds the bytes, also once retired"
    ),
)
