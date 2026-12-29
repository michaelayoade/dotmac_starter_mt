"""The definitions of workflow runtime's records. Its commands write them; this says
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

from dotmac_workflow_runtime.automation_models import AutomationRule, AutomationSetActor
from dotmac_workflow_runtime.models import WorkflowExecution

existing(
    AutomationRule,
    kind(
        "automation_rule",
        "Automation",
        read="workflow_runtime.automations.read",
        change="workflow_runtime.automations.manage",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="name",
        ends="enabled",
        made_by=(
            "dotmac_workflow_runtime.ready_sets:switch_on",
            "dotmac_workflow_runtime.automations:save_rule",
        ),
    ),
    name=text("Name", 120),
)


existing(
    AutomationSetActor,
    kind(
        "automation_set_actor",
        "Automation set owner",
        read="workflow_runtime.automations.read",
        change="workflow_runtime.automations.manage",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="set_code",
        ends=kept("Runs are recorded against it."),
        made_by=("dotmac_workflow_runtime.ready_sets:switch_on",),
    ),
    set_code=text("Set code", 80),
)

# History off: not switched on until it asks the record's own right
# (D-493); today's writers are not changed.
audited(record=False)(WorkflowExecution)
