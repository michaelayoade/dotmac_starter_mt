# dotmac-campaigns changelog

## Unreleased (0.1.0a2+dev, unpublished source)

Published 0.1.0a2 stays immutable. These corrections are fix-forward only: a2
cannot parse `delivery_held` or `complaint`.

- An accepted receipt settles a step where the successor permits it; a refusal
  settles the rest of the chain so a campaign can complete.
- The delivery gate decides allowed, refused or held (paused campaign), returns
  the exact message only on allow, and never rewrites a settled step.
- `campaigns.delivery_intent.v2` carries only the dispatch id; v1 is no longer
  emitted. Adopters must have zero v1 outbox rows.
- `ca_0004_delivery_html` adds the nullable `rendered_html` column.
- `complaint` delivery state, constant-cost counter deltas, paged reads and
  `repair_progression`.

## 0.1.0a2 — release candidate

- Typed dated occurrences for one-time greetings with an explicit IANA zone.
- Optional revision-owned delivery deadlines, distinct from retention.
- Deadline checks before intent publication and immediately before transport;
  expiry cannot overwrite earlier terminal delivery observations.
- Nullable ca_0002 expansion preserves existing unbounded campaigns.
- ca_0002 also repairs the shared snapshot trigger's table-specific field
  access while preserving frozen snapshots and recipient privacy scrubbing.

- Typed recipient stops for replies and quote requests, enforced at timer
  acceptance and at final delivery admission, with terminal history retained.
- The ca_0003 expansion persists tenant-scoped recipient stop evidence.

Publication requires protected-main release CI. Product adoption and Selfcare
activation are separate.

## 0.1.0a1 — 2026-08-21

Published, installed back from the private index, conformance-checked and
tagged from exact protected-main revision `ae5369c0` by release run
`32484270372`. Publication is supply-chain evidence only; it composes no product
and moves no authority.

Initial tenant-only extraction from Dotmac Sub, with CRM tracking/correlation
parity and explicit retirement evidence.

- Immutable campaign revisions, steps, audiences and recipient snapshots.
- One-time/nurture progression through a typed Durable Timers seam.
- Kernel-consent receipts at audience, delayed-step and final-delivery gates.
- Kernel-outbox delivery intents with missing-publication reconciliation.
- Deduplicated delivery/open/click/reply observations and monotonic projections.
- Explicit PII/evidence retention, privacy scrubbing and rebuildable counters.
- Typed renderer, sender and timer ports plus fakes/conformance checks.
