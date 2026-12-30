# dotmac-finance changelog

## Retired — 2026-12-27

- Taken out of active composition and the release list; source removed. The
  released `fn_0001` step stays. See `README.md`.

## Unreleased — source marker `0.2.0a1+dev`, no version allocated

- A missing compiled part is reported as `No module named
  'dotmac_finance._native'` instead of as a circular import.

## 0.2.0a1 — Unreleased

- Compute ordered carrying and unimpaired depreciation trajectories in a private
  Rust batch with checksum-pinned, statically bundled libmpdec. Preserve Decimal
  context, ordered failures and the existing Python service/persistence loop.
- Source builds carry the shared arithmetic source crate and upstream license.

## 0.1.0a1 — 2026-08-21

Published, installed back from the private index, conformance-checked and
tagged from exact protected-main revision `20d24703` by release run
`32478900310`. Publication is supply-chain evidence only; it composes no product
and moves no authority.

Initial tenant-only fixed-asset accounting extraction from Dotmac ERP.

- Opaque asset books in functional currency with cost/revaluation models.
- Prospective straight-line, declining-balance and double-declining schedules.
- Separation-of-duties posting and stale-snapshot refusal.
- IAS 36 recoverable-amount impairment, capped reversals and running balances.
- Revaluation reserve/profit-or-loss allocation and disposal gain/loss.
- Immutable balanced accounting consequences and append-only book events.
- Forced RLS, tenant-composite relationships and real-PostgreSQL canaries.
