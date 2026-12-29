# Changelog — dotmac-numbering

All notable changes to the `dotmac-numbering` distribution.

## An old prefix stays away after "nobody can say" (unreleased, not tested)

- D-1938: where nobody could say the last number after a restore, the series
  can't be given an earlier prefix again. **Narrowing.**

## App health names held series (unreleased, not tested)

- D-1936: after a restore, the health page names every series that gives no
  number until somebody has answered for it.

## What a customer reads while a number is held (unreleased, not tested)

- A customer or a reseller reads the company's sentence, not where staff answer.

## After MONEY's reading of the restore work (unreleased, not tested)

- After an unread restore the invoice series can be answered before its first
  invoice (it is declared), and a restart planned for a later day is asked with
  the rest (D-1902).

## After a restore: a person answers first (unreleased, not tested)

- D-1902: where the last numbers couldn't be read, the period of the pause, the
  one before it, the one after it and a series that never restarts give no number
  until a person has answered once: "After a restore" on the list of series. The
  proposal is accepted, a last number is said (the greater of the two counts), or
  nobody can say and the series gets a new prefix. A preview shows no number
  until then. No database step.

## After a restore: the day of the pause (unreleased, not tested)

- The day of the pause is taken with the kernel's `company_day`; without a company it stays the UTC day. No change of behaviour.

## After a restore: larger jumps (unreleased, not tested)

- D-1795: not read, twice what the series gave out in its last 31 days is left
  free for each month the backup is old, at least the setting. The setting can't
  go below 100.


## Unreleased

- D-1795: after a restore a counter moves past the numbers that may have been
  given out before its first one: to the last number read from the replaced
  database, or, not read, by the setting "Numbers left free after a restore"
  (100), at least what the series gave out in its last 31 days, times the number
  of restores of that backup. Step `nu_0007`; a settings page under the existing
  rights (not tested). A period that begins after the restore moves too where
  a number of it was read.
- A record that has its number gets the same one on any later day (not tested).

## 0.1.0a8 — unreleased

- `DocumentNumbers.taken` is optional: given exact number texts, it answers
  those on a document. The module then finds the next free number by equality,
  in every width up to 12 digits, when every year and month shown also restarts
  the counter. Without it, and for other formats, `used_values` is asked as
  before.
- The live preview is sent only the fields it calculates with, never the reason.
- A scheduled format is shown to everyone who may see the series.
- Advancing a number says how many numbers will be skipped, counted between the
  current and new numbers shown.
- Periods of an earlier reset policy are no longer offered for advancing.
- "Save format", "Advance number", "Cancel scheduled change".
- Given both `is_used` and `documents`, `documents` is asked only once
  `is_used` finds the number taken.
- A `used_values` answer that is not ascending from `start`, or longer than
  `limit`, is refused as `numbering.unusable_document_answer`.
- `numbering_findings` reports a missing declared series as `not_configured`
  and goes on.
- **A used series can get another format**: `change_format` from the next number
  or for documents dated from a day on, `withdraw_format` until then,
  `format_on`, `planned_format`, `format_changes`. The app's series code stays,
  numbers given out stay, and `allocate` and `preview` pass over any text the
  series gave out before. A strict series still has one format.
- `NumberSeries` keeps the format a series began with; `format_on` answers for a
  date. `numbering_findings` reads every format of a series.
- `declare_series` and `DeclaredSeries`: the series an app has, with their names
  and where their numbers are found, for the page and for `allocate`.
- `preview` takes `proposed` (a format that is not saved) and `default`.
- `advance_to_at_least` takes `repaired_by_name`: a move a person made.
- Document numbering, for staff: a list of every declared and stored series with
  its next number, reset, last use and a waiting format; it finds a name, a
  prefix or a number as shown. A series opens in the side panel, or as a page of
  its own, with three actions: edit format, with what it changes beside the
  fields; advance counter, forward only, checked while typing and by the server;
  history. The second of two people who edit at once is told so. A refusal keeps
  the input.
- `number_pattern` writes a format in one line; `preview` takes `starting`.
- Migration `nu_0004_series_formats`, both planes: `series_formats` (append-only),
  the name on `series_repairs`, an index for the last use. No downgrade; the
  previous code runs on the schema while no series has a later format.
- Permissions `numbering.series.read`, `.format` and `.advance`, the last two
  only beside the first; audit actions
  `numbering.series.format_changed` and `.advanced`.
- Staff console only: the kernel refuses a module page under `/platform`, so
  platform-plane series have no page yet.
- The tenant plane needs `tenant_audit_log.v1` and `tenant_settings.v1`, verified
  by `nu_0005` and `nu_0006`: bind both before upgrading.
- Floors: kernel `>=0.1.0a113`, `dotmac-ui` `>=0.1.0a10`.

## 0.1.0a7 — unreleased

- Series setting `join_year_month` ("year and month together", default off):
  `EXP-202612-0001` instead of `EXP-2026-12-0001`. It needs both year and month,
  and freezes with the other format fields once a number was given.
- Migration `nu_0003_join_year_month`, both planes. Existing series keep their
  format. No downgrade.
- `DocumentNumbers`, an application's one declaration of where a series' numbers
  are stored. `allocate` and `preview` take it as `documents=`: used values are
  asked for in portions and the first gap is taken, so a used block of any size
  is passed (before, more than `max_skips` in a row raised). One high number
  causes no jump. `is_used` and `highest_used` keep working.
- `preview` takes the same arguments as `allocate`, gives the same number if
  nobody allocates in between, writes nothing, and answers for a series not yet
  created from the declaration's `default`.
- `numbering_findings`: a read-only list of duplicate and unreadable numbers.

## 0.1.0a6 — unreleased

- `allocate` can pass over numbers that are already on documents: `is_used`
  (asked about each candidate, at most `max_skips` further times) and
  `highest_used` (go past it in one step). Skipped numbers are recorded as a
  series repair; an error changes nothing; a replay returns the same number.
  Without the new arguments nothing changes. No migration.

## 0.1.0a5 — unreleased (numbered in the tree for dependants)

- `ensure_series`: create a series from a declared default if the code has
  none; an existing series is never reconfigured.

## 0.1.0a4

- Kernel floor is `>=0.1.0a98` for the public engine-free transaction seam;
  a97 lacks that import surface. Historical a3/a2 floor facts below are unchanged.

- Extend the existing numbering owner with strict immutable creation and
  explicit enrollment of existing series, immutable collision domains and
  exact-string claims across replacement codes, caller-transaction historical
  and external reservations, and immutable configuration/period read DTOs.
- Add `nu_0002_replacement_domains` for selected tenant/platform planes;
  preserve released `nu_0001_numbering` bytes and unenrolled caller behavior.
- Keep kernel idempotency as the replay owner and preserve legacy allocation
  fingerprints. Enrollment/replacement does not authorize an ERP or Sub switch.
- New canaries are authored for hosted CI. This candidate is not published or
  accepted by consumers; PostgreSQL proof and release/consumer gates remain due.

## 0.1.0a3

Retained release tag `dotmac-numbering-v0.1.0a3` carries
`ModuleReleaseTagEvidence.v1`, peeled source
`62ecb6b0e198ba08bef9a096037194a9dfca4da0`, verification run `39010380319`.
This corrects the earlier proposal-only description; the local evidence does
not replace a fresh registry check for a new adopter.

- Typed service queries and explicit tenant/platform series construction;
  an unknown scope is refused before creating a series.
- Strict validation of idempotency allocation results rather than coercing
  malformed result values. Kernel floor remains `>=0.1.0a66`.
- No migration or allocation algorithm change relative to a2.

## 0.1.0a2 — 2026-08-15

Declares the kernel prerequisite this module was already consuming.
`0.1.0a1` was never published; nothing is in the field on the undeclared shape.

`allocate` delegates at-most-once to `dotmac_kernel.idempotency` (hard rule 23)
and therefore writes `public.idempotency_records` /
`public.platform_idempotency_records` at request time. Nothing in `nu_0001`
creates those tables, so the dependency existed only in the call: against an
adopter running its own tenant lineage that had never run the kernel's, this
module passed every gate, migrated cleanly, and would raise `UndefinedTable` on
the first allocation. Found by the ERP adoption dossier
(`docs/inventories/numbering-erp-adoption-slice.md`).

### Changed

- `ModuleManifest.requires` and `nu_0001`'s `COMMON_REQUIRES` gain
  `idempotency_ledger.v1` — COMMON, not plane-specific: both planes call one of
  the pair. Verified at migration time, which is the last moment a missing
  ledger is a failed deploy rather than a failed allocation in production.
- Kernel floor raised to `>=0.1.0a66`, the release that publishes the name. A
  kernel below it HAS the tables but does not know the name, so
  `validate_prerequisites` refuses the manifest at import.

## 0.1.0a1 — 2026-08-15

First release. Allocation and formatting of configured document series on
declared tenant and platform planes, with an immutable receipt per allocation.

- `allocate` reserves the next value under `SELECT ... FOR UPDATE`, joins the
  caller's transaction and never commits.
- Replay by `(scope, series_code, idempotency_key)` returns the original
  formatted number; a changed request fingerprint conflicts.
- `reference_date` is a required business input. The module reads no clock.
- Reset boundaries compare periods by **ordering**, so a backdated allocation
  continues the current period instead of restarting it.
- `advance_to_at_least` repairs a counter forward to proven evidence and has no
  path that rewinds one or removes a receipt.
- One formatter, shared by allocation and preview.
- An unconfigured `series_code` fails closed; nothing is auto-created.

Requires kernel `>=0.1.0a65`, the release that allocated `mod_numbering`.
(Superseded by 0.1.0a2's floor.)
