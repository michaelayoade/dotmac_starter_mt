"""The definitions of integration's records. Its commands write them; this says
what each is and how it ends. An empty part is not said yet, for its owner."""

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

from dotmac_integration.checks import TenantValueCheck
from dotmac_integration.models import TenantConnectorInstallation
from dotmac_integration.retention import TenantDeliveryLegalHold, TenantReceiptLegalHold

existing(
    TenantConnectorInstallation,
    kind(
        "connector_installation",
        "Connection",
        read="integration.connections.read",
        change="integration.connections.manage",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="name",
        ends="retired_at",
        made_note=(
            "dotmac_integration.lifecycle:create_draft; built through the "
            "plane's alias."
        ),
    ),
    name=text("Name", 160),
)


#: Rights these definitions need that the module had not declared.
RIGHTS = (
    PermissionSpec(
        "integration.value_check.read", "See value check records.", ("admin",)
    ),
    PermissionSpec(
        "integration.value_check.change", "Change value check records.", ("admin",)
    ),
)

# History off: not switched on until it asks the record's own right
# (D-493); today's writers are not changed.
audited(record=False)(TenantDeliveryLegalHold)
# History off: not switched on until it asks the record's own right
# (D-493); today's writers are not changed.
audited(record=False)(TenantReceiptLegalHold)
# History off: not switched on until it asks the record's own right
# (D-493); today's writers are not changed.
audited(record=False)(TenantValueCheck)
existing(
    TenantValueCheck,
    kind(
        "value_check",
        "Value check",
        read="integration.value_check.read",
        change="integration.value_check.change",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="field",
        ends=kept("What was checked, and what came of it."),
        made_by=("dotmac_integration.checks:_start",),
    ),
    field=text("Field", 120),
)
