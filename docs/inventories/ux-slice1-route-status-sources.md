# UX slice 1: route page declarations and status vocabulary — sources

Dated 2026-12-16. Product-first evidence (AGENTS.md rule 24) for the two halves
of UX slice 1 (ADR 0006, amendment "2026-12-16 (user-facing design principles)").
Facts, not mandates; nothing here is a licence to extract further code.

## 1. Route page declarations: greenfield after inventory

Neither product has a route-to-title registry to port, so this half is new
design, not an extraction.

- dotmac_sub: no route/title registry. Titles are per-view literals, for example
  `app/web/admin/projects.py:249-382`.
- dotmac_erp: no route/title registry. `app/services/admin/web/common.py:409-426`
  takes `page_title` as an argument supplied by each view.
- Commit pins read for this finding: Sub `d8f2aecdfd1a0212979a627e22b6a2d564bd7646`
  and ERP `7f45538bfc1b51634439217db22f237f9246b95e` (origin/main, 2026-12-16).
  The census dossier (`docs/inventories/presentation-layer-sources.md` § 6,
  lines 646-745) pins Sub `5ffdb1a945b4c50b63d787579d619b12e062e6bb` and ERP
  `7b62974b366eead1b32bead380e47d9cf10ec4c7`.
- Not exhaustively checked: navigation lists in either product. "No registry"
  means no central route-to-title mapping was found by search, not that nav
  data does not exist.

## 2. Status vocabulary: product-first from Sub, with departures

- Qualifying source: dotmac_sub `app/schemas/status_presentation.py:10-29` (five
  `StatusTone` values and seven `StatusIcon` values). The per-status mapping in
  Sub's `app/services/status_presentation.py` was not counted.
- Legacy writer: dotmac_erp `templates/components/macros.html` (`status_badge`
  at L13-149, `badge_classes` at L17-122).

### Deliberate departures from Sub

- No `aria-label` naming the tone ("status: warning" is engineering language);
  the visible label is the accessible name.
- No `role="status"` (it would turn every badge into a live region).
- No icon yet (needs a dotmac-ui icon set; deferred with breadcrumb `parent`).
- The mapping from stored value to label and tone lives in a module-owned
  declaration (kernel `status_vocabularies`), not in the component.

### ERP characterisation against the five tones (R1 input)

The dossier says ERP's `badge_classes` has 79 entries; a key-line count finds
about 104 including space/underscore aliases. The two numbers are NOT
reconciled here. Class-level fit:

| ERP class | Colour | Proposed tone | Examples |
|---|---|---|---|
| badge-approved | green | positive | ACTIVE, APPROVED, HEALTHY, OPEN |
| badge-paid | blue | info | PAID, COMPLETED, RECEIVED, FILED |
| badge-posted | teal | info (ambiguous, could be positive) | POSTED, POSTED_TO_INVENTORY |
| badge-pending | amber | warning | PENDING, DEGRADED, LOW, IN_PROGRESS |
| badge-at-reorder | orange | warning | REACHED/AT/APPROACHING REORDER |
| badge-overdue | red | negative | OVERDUE, CRITICAL, FAULTY |
| badge-rejected | red | negative | REJECTED, CANCELLED, UNHEALTHY |
| badge-draft | grey | neutral | DRAFT, UNKNOWN, INACTIVE, CLOSED, VOIDED |

Open for the ERP adopter, not blockers (R1: the 2026-12-16 amendment supersedes
the census wait):

- `CR`/`CREDIT` and `DR`/`DEBIT` are accounting direction, not health, and should
  not be statuses in a vocabulary.
- Lifecycle-end values (`RETIRED`, `EXPIRED`, `DISPOSED`, `SUPERSEDED`) are a
  judgement call; neutral is proposed.
- `POSTED` (teal) is ambiguous between info and positive.
- `INFO` as a status is questionable.
- Dark-mode variants and exact entry counts were not analysed.

## 3. Release coordinates read

| Tag | Tag object | Peeled commit |
|---|---|---|
| `dotmac-kernel-v0.1.0a112` | `e2f361e7ae33f95c18921cbacf551066e046e45f` | `48a905cbf1f011c89b7e74f2d2f3210851701a4e` |
| `dotmac-ui-v0.1.0a9` | `260da5eb7035835cd830387b9fc70871d28ae345` | `0aeed7c319e6fd11ed1e718b8172c972a958b2dd` |
| `dotmac-durable-timers-v0.1.0a3` | `67fd3bc577858304ab33638763e7ede1f62019bf` | `5b73b6d1ec405d850dce7f2fd145b1a2c642fbec` |

These are annotated tags. The reader's SHAs are the tag objects; the peeled
durable-timers commit matches the one the plan cited from
`module-release-verifications.json`, so there is no discrepancy. No release
record was edited.

## 4. Consumers

> Split note (2026-12-17): the durable-timers adopter moved to PR B
> (`feat/ux-slice1b-durable-timers-adopter`), which lands after the kernel
> release because durable-timers' `kernel-floors` check needs the released API.
> PR A has no adopter; the paragraph below describes PR B.

Durable-timers is a REFERENCE consumer of both halves (the reference assembly
does not compose it). It is not independent adoption evidence. Candidate
consumers of `status_badge`: Sub and ERP.
