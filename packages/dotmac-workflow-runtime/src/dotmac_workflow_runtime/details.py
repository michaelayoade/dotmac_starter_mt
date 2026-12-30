"""Details and evidence of workflow runtime: each is seen through its parent with the
parent's rights, so that its links say who reads, writes and sees. No list,
page or export comes with it."""

from __future__ import annotations

from dotmac_kernel.audit_columns import audited, declaration_of
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    THROUGH_PARENT,
    Kept,
    Lifecycle,
    existing,
    kept,
    kind,
    link,
)

from dotmac_workflow_runtime.automation_models import (
    AutomationRuleVersion,
    AutomationRun,
)


def _part(
    model: type,
    code: str,
    name: str,
    read: str,
    change: str,
    title: str,
    column: str = "",
    parent: str = "",
    said: str = "",
    ends: str | Kept = "",
    made_by: tuple[str, ...] = (),
) -> None:
    """``column``: the key to the parent; without one, a record of its own."""
    # no change history: nothing was recorded before, and none is added here
    if declaration_of(model.__table__) is None:  # type: ignore[attr-defined]
        audited(record=False)(model)
    existing(
        model,
        kind(
            code,
            name,
            read=read,
            change=change,
            lifecycle=Lifecycle(),
            sees=THROUGH_PARENT if column else EVERYONE_WITH_THE_RIGHT,
            parent=column,
            title=title,
            ends=ends,
            made_by=made_by,
        ),
        **({column: link(parent, said)} if column else {}),
    )


_part(
    AutomationRuleVersion,
    "automation_rule_version",
    "Rule version",
    "workflow_runtime.automations.read",
    "workflow_runtime.automations.manage",
    "id",
    "rule_id",
    "automation_rule",
    "Rule",
    ends=kept("A version of a rule that runs were made under."),
    made_by=(
        "dotmac_workflow_runtime.ready_sets:_publish",
        "dotmac_workflow_runtime.ready_sets:switch_on",
        "dotmac_workflow_runtime.automations:save_rule",
    ),
)
_part(
    AutomationRun,
    "automation_run",
    "Rule run",
    "workflow_runtime.automations.read",
    "workflow_runtime.automations.manage",
    "status",
    "rule_id",
    "automation_rule",
    "Rule",
    ends=kept("What a rule did."),
    made_by=(
        "dotmac_workflow_runtime.automations:raise_timed",
        "dotmac_workflow_runtime.automation_again:try_again",
    ),
)
