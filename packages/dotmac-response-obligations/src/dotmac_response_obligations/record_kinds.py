"""The definitions of response obligations's records. Its commands write them; this says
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

from dotmac_response_obligations.models import ResponseClock, ResponsePolicy

#: Rights these definitions need that the module had not declared.
RIGHTS = (
    PermissionSpec(
        "response_obligations.clock.read", "See response clock records.", ("admin",)
    ),
    PermissionSpec(
        "response_obligations.clock.change",
        "Change response clock records.",
        ("admin",),
    ),
    PermissionSpec(
        "response_obligations.policy.read", "See response policy records.", ("admin",)
    ),
    PermissionSpec(
        "response_obligations.policy.change",
        "Change response policy records.",
        ("admin",),
    ),
)

# History off: not switched on until it asks the record's own right
# (D-493); today's writers are not changed.
audited(record=False)(ResponseClock)
existing(
    ResponseClock,
    kind(
        "response_clock",
        "Response clock",
        read="response_obligations.clock.read",
        change="response_obligations.clock.change",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="subject_reference",
        ends=kept("Whether a promise was met."),
        made_by=("dotmac_response_obligations.service:_create",),
    ),
    subject_reference=text("Subject reference", 180),
)

# History off: not switched on until it asks the record's own right
# (D-493); today's writers are not changed.
audited(record=False)(ResponsePolicy)
existing(
    ResponsePolicy,
    kind(
        "response_policy",
        "Response policy",
        read="response_obligations.policy.read",
        change="response_obligations.policy.change",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="name",
        ends="active",
        made_by=("dotmac_response_obligations.service:save_policy",),
    ),
    name=text("Name", 160),
)
