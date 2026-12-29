"""Details and evidence of approvals: each is seen through its parent with the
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

from dotmac_approvals.models import ApprovalDecision, ApprovalWithdrawal, ProcessRunStep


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
    seen_also: str = "",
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
            seen_also=seen_also,
            ends=ends,
            made_by=made_by,
        ),
        **({column: link(parent, said)} if column else {}),
    )


_part(
    ApprovalDecision,
    "approval_decision",
    "Decision",
    "approvals.run.manage",
    "approvals.run.manage",
    "action",
    "request_id",
    "approval_request",
    "Request",
    ends=kept("Who decided what, and when."),
    made_by=(
        "approvals.items.approve",
        "approvals.items.reject",
        "approvals.items.send_back",
        "dotmac_approvals.processes:record_vote",
    ),
)
_part(
    ApprovalWithdrawal,
    "approval_withdrawal",
    "Withdrawal",
    "approvals.run.manage",
    "approvals.run.manage",
    "authority_ref",
    "request_id",
    "approval_request",
    "Request",
    ends=kept("Who withdrew a request for approval."),
    made_by=("dotmac_approvals.service:_withdraw_tenant_approval",),
)
_part(
    ProcessRunStep,
    "approval_run_step",
    "Step of a run",
    "approvals.run.manage",
    "approvals.run.manage",
    "label",
    "run_id",
    "approval_run",
    "Run",
    "its approver and whoever asked, in the approvals inbox",
    ends=kept("A step an approval went through."),
    made_by=("dotmac_approvals.processes:start_run",),
)
