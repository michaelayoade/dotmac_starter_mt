"""Details and evidence of ai operations: each is seen through its parent with the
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

from dotmac_ai_operations.models import (
    AIExecutionAttempt,
    AIInsight,
    AIOperation,
    AIPolicyVersion,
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
    made_note: str = "",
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
            made_note=made_note,
        ),
        **({column: link(parent, said)} if column else {}),
    )


_part(
    AIOperation,
    "ai_operation",
    "Assistant request",
    "ai_operations.settings.read",
    "ai_operations.settings.manage",
    "operation_kind",
    ends=kept("The log of what was asked of the assistant."),
    made_note="Nothing makes one yet: that is stage 5 of the AI plan.",
)
_part(
    AIExecutionAttempt,
    "ai_execution_attempt",
    "Attempt",
    "ai_operations.settings.read",
    "ai_operations.settings.manage",
    "attempt_key",
    "operation_id",
    "ai_operation",
    "Request",
    ends=kept("What was tried for a request."),
    made_note="Nothing makes one yet: that is stage 5 of the AI plan.",
)
_part(
    AIInsight,
    "ai_insight",
    "Insight",
    "ai_operations.settings.read",
    "ai_operations.settings.manage",
    "insight_type",
    "operation_id",
    "ai_operation",
    "Request",
    ends=kept("What the assistant said for a request."),
    made_note="Nothing makes one yet: that is stage 5 of the AI plan.",
)
_part(
    AIPolicyVersion,
    "ai_policy_version",
    "Policy version",
    "ai_operations.settings.read",
    "ai_operations.settings.manage",
    "policy_digest",
    "policy_id",
    "ai_policy",
    "Policy",
    ends=kept("A published version of a policy."),
    made_note="Nothing makes one yet: that is stage 5 of the AI plan.",
)
