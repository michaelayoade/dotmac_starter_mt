"""Definitions of application directory's records. Its commands write them; this says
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

from dotmac_application_directory.models import ApplicationBinding

#: Rights these definitions need that the module had not declared.
RIGHTS = (
    PermissionSpec(
        "application_directory.binding.read",
        "See connected application records.",
        ("admin",),
    ),
    PermissionSpec(
        "application_directory.binding.change",
        "Change connected application records.",
        ("admin",),
    ),
)

# History off: not switched on until it asks the record's own right
# (D-493); today's writers are not changed.
audited(record=False)(ApplicationBinding)
existing(
    ApplicationBinding,
    kind(
        "application_binding",
        "Connected application",
        read="application_directory.binding.read",
        change="application_directory.binding.change",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="application_code",
        ends=kept("Ends by being disconnected; the binding stays."),
        made_by=("application_directory.binding.create",),
    ),
    application_code=text("Application code", 64),
)
