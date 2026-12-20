"""`dotmac-approvals` — one decision, and never the transition that follows.

> Has the required set of eligible actors approved **this exact content** under
> **this exact policy revision**, and is that decision still valid?

That is the whole of it. The module answers
`pending | approved | rejected | cancelled | withdrawn` and emits an event; the
subject's owner performs its own guarded transition. Approving a payment does
not post it.

Boundary: ADR-0026, "Approvals decide approval, never the transition".
Source evidence: the A1 audit and its 24-row disposition ledger under
`docs/inventories/`.

Public surface, by file:

- `contracts` — the frozen vocabulary and every typed refusal;
- `policy` — the rules, pure and shared by both planes;
- `service` — the two explicitly named plane surfaces, writes and READS alike
  (`list_*_requests`, `get_*_request`, `*_decision_history`, `get_*_policy`,
  `list_*_policy_versions`), all answering in the typed values of `contracts`
  and never in ORM rows;
- `outbox` — the mandatory public withdrawal command and the generic event
  adapter onto the kernel's transactional outbox;
- `models`, `manifest` — persistence and registration;
- `migrations` — `versions_dir()`, where a consuming assembly finds the `ap`
  lineage to compose into its `version_locations`.

What this package deliberately does not contain: Money, currency or FX (routing
is the domain's — ADR-0026 § 7a), a subject-type vocabulary (the consuming
module declares its own — § 4), and any import of a consuming domain.
"""

from dotmac_approvals.contracts import (
    ActionRefusal,
    Actor,
    ApprovalError,
    ApprovalEvent,
    ApprovalHoldRefusal,
    ApprovalLevel,
    ApprovalNotHeld,
    ApprovalState,
    ApproverKind,
    ContentChanged,
    DecisionAction,
    DecisionView,
    DuplicateDecision,
    Evaluation,
    HeldPlatformApproval,
    InvalidPolicy,
    MFARequired,
    NotEligible,
    NotRequester,
    PolicyNotFound,
    PolicyRevision,
    PolicyVersionExists,
    PolicyView,
    RecordedDecision,
    RequestAction,
    RequestDetail,
    RequestFilter,
    RequestNotPending,
    RequestPage,
    RequestView,
    SelfApprovalRefused,
    SoDRule,
    SoDViolation,
    WithdrawalEvidence,
    WithdrawalReferenceConflict,
    WithdrawalRefused,
)
from dotmac_approvals.manifest import module
from dotmac_approvals.migrations import versions_dir
from dotmac_approvals.outbox import (
    emit_platform_events,
    emit_tenant_events,
    withdraw_platform_approval,
    withdraw_tenant_approval,
)
from dotmac_approvals.service import (
    ApprovalOutcome,
    cancel_platform_request,
    cancel_tenant_request,
    evaluate_platform_approval,
    evaluate_tenant_approval,
    record_platform_decision,
    record_tenant_decision,
    request_platform_approval,
    request_tenant_approval,
)

__version__ = "0.1.0a10"

__all__ = [
    "ActionRefusal",
    "Actor",
    "ApprovalError",
    "ApprovalEvent",
    "ApprovalHoldRefusal",
    "ApprovalLevel",
    "ApprovalNotHeld",
    "ApprovalOutcome",
    "ApprovalState",
    "ApproverKind",
    "ContentChanged",
    "DecisionAction",
    "DecisionView",
    "DuplicateDecision",
    "Evaluation",
    "HeldPlatformApproval",
    "InvalidPolicy",
    "MFARequired",
    "NotEligible",
    "NotRequester",
    "PolicyNotFound",
    "PolicyRevision",
    "PolicyVersionExists",
    "PolicyView",
    "RecordedDecision",
    "RequestAction",
    "RequestDetail",
    "RequestFilter",
    "RequestNotPending",
    "RequestPage",
    "RequestView",
    "SelfApprovalRefused",
    "SoDRule",
    "SoDViolation",
    "WithdrawalEvidence",
    "WithdrawalReferenceConflict",
    "WithdrawalRefused",
    "__version__",
    "cancel_platform_request",
    "cancel_tenant_request",
    "emit_platform_events",
    "emit_tenant_events",
    "evaluate_platform_approval",
    "evaluate_tenant_approval",
    "module",
    "record_platform_decision",
    "record_tenant_decision",
    "request_platform_approval",
    "request_tenant_approval",
    "versions_dir",
    "withdraw_platform_approval",
    "withdraw_tenant_approval",
]
