# Compatibility

| Surface | Contract |
|---|---|
| Python | `>=3.11,<3.14` |
| Kernel | `>=0.1.0a106` |
| Modules | `dotmac-approvals`, `dotmac-files` and `dotmac-numbering` are installed and their migrations composed |
| Persistence | Tenant plane, `mod_expenses` |

## Breaking: one way to decide a claim

`submit_claim` and `apply_claim_decision` are removed. A decision can no longer
be applied to a claim from an opaque reference.

| Was | Now |
|---|---|
| `submit_claim` | `submit_claim_for_approval`, by the claimant, with the people port |
| `apply_claim_decision` | `vote_on_claim`; the completing vote applies the decision |
| `cancel_claim` on a submitted claim | `cancel_claim_approval` |

A claim left submitted by `0.1.0a1` or `0.1.0a2` has no approval run. It cannot
be decided; `cancel_claim` still cancels it. Claims already decided, and claim
liabilities, are unaffected.

## Breaking: one way to decide a request

`submit_request` and `apply_request_decision` are removed, as for claims.

| Was | Now |
|---|---|
| `submit_request` | `submit_request_for_approval`, by the requester, with the people port |
| `apply_request_decision` | `vote_on_request` |
| `cancel_request` on a submitted request | `cancel_request_approval` |

A request left submitted by an earlier version has no approval run and cannot be
decided; `cancel_request` still cancels it. An approved one still seeds a claim,
but that claim is approved like any other: only an approval made through
approvals counts as approved before.

Consumers checked on 2026-12-22 (ERP, ERP v2, Sub, Academy and the other Starter
packages, all branches): none calls a removed command.

Consumers checked on 2026-12-22 (ERP, ERP v2 on every branch, Sub, Academy, the
reference application and the other Starter packages): none calls a removed
command.

## Breaking: review changes, 22 December 2026

- `vote_on_claim` and `complete_claim_task` require `shown`.
- A positive liability adjustment may not raise a liability above the claim's
  approved total.
- **Release blocker:** `dotmac-approvals` and `dotmac-numbering` floors must be
  raised to the versions that ship `Shown`, `lock_run`, `start_run` and
  `ensure_series`. No published version does.
