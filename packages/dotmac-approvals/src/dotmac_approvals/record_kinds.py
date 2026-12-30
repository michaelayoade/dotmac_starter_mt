"""The definitions of approvals's records. Its commands write them; this says
what each is. An empty part is not said yet, for its owner."""

from __future__ import annotations

from dotmac_kernel.audit_columns import audited
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    Lifecycle,
    existing,
    kept,
    kind,
    removed_only,
    text,
)

from dotmac_approvals.models import (
    ApprovalDelegation,
    ApprovalPolicy,
    ApprovalRequest,
    AuthorityLimit,
    ProcessDefinition,
    ProcessRun,
    ProcessSetting,
)

# History off: not switched on until it asks the record's own right
# (D-493); today's writers are not changed.
audited(record=False)(ApprovalDelegation)
existing(
    ApprovalDelegation,
    kind(
        "approval_delegation",
        "Approval delegation",
        read="approvals.delegation.manage",
        change="approvals.delegation.manage",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="starts_on",
        ends="revoked_at",
        made_by=("approvals.delegations.delegate",),
    ),
)

# History off: not switched on until it asks the record's own right
# (D-493); today's writers are not changed.
audited(record=False)(ApprovalPolicy)
# History off: not switched on until it asks the record's own right
# (D-493); today's writers are not changed.
audited(record=False)(ApprovalRequest)
existing(
    ApprovalRequest,
    kind(
        "approval_request",
        "Approval request",
        read="approvals.run.manage",
        change="approvals.run.manage",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="policy_code",
        ends=kept("Who asked for approval, and the " "answer."),
        made_by=("dotmac_approvals.processes:_advance",),
    ),
    policy_code=text("Policy code", 120),
)

# History off: not switched on until it asks the record's own right
# (D-493); today's writers are not changed.
audited(record=False)(AuthorityLimit)
existing(
    AuthorityLimit,
    kind(
        "authority_limit",
        "Approval limit",
        read="approvals.authority_limit.manage",
        change="approvals.authority_limit.manage",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="process_code",
        ends=removed_only("when a person takes the limit " "away"),
        made_by=("approvals.limits.set_limit",),
    ),
    process_code=text("Process code", 120),
)

# History off: not switched on until it asks the record's own right
# (D-493); today's writers are not changed.
audited(record=False)(ProcessDefinition)
existing(
    ProcessDefinition,
    kind(
        "approval_process",
        "Approval process",
        read="approvals.process.read",
        change="approvals.process.publish",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="process_code",
        ends=removed_only(
            "while a draft that is discarded; a published version " "stays"
        ),
        made_by=(
            "approvals.processes.add_step",
            "approvals.processes.remove_step",
            "dotmac_approvals.processes:_pinned_definition",
            "dotmac_approvals.processes:save_draft",
        ),
    ),
    process_code=text("Process code", 120),
)

# History off: not switched on until it asks the record's own right
# (D-493); today's writers are not changed.
audited(record=False)(ProcessRun)
existing(
    ProcessRun,
    kind(
        "approval_run",
        "Approval run",
        read="approvals.run.manage",
        change="approvals.run.manage",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="process_code",
        ends=kept("How an item was approved."),
        made_by=("dotmac_approvals.processes:start_run",),
    ),
    process_code=text("Process code", 120),
)

# History off: not switched on until it asks the record's own right
# (D-493); today's writers are not changed.
audited(record=False)(ProcessSetting)
existing(
    ProcessSetting,
    kind(
        "approval_process_setting",
        "Approval process setting",
        read="approvals.process.read",
        change="approvals.process.manage_settings",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="process_code",
        ends=kept("The setting of a declared process: changed only."),
        made_by=("approvals.processes.settings",),
    ),
    process_code=text("Process code", 120),
)
