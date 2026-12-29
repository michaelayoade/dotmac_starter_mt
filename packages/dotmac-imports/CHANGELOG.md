# dotmac-imports changelog

## Who sees what a kind's calls give is said (unreleased, not tested)

- `imports.kinds`: `entry_right`. Words only; no right changes.

## Actions that always ended in an error (unreleased, not tested)

- D-1824: using a matching keeps a joined file's row places.

## The record's owner says something where its file is loaded (unreleased, not tested)

- `ImportKind.notes`, one line each on "New import".

## Refused documents may be left out with a tick (unreleased, not tested)

- Journals and orders: a checked file whose only fault is whole documents offers "Leave these N out"; they stay on the run by name with their reason and come back in "Rejected rows". Default: all or nothing.

## Journals and orders are taken back as untouched drafts (unreleased, not tested)

- A money kind is taken back only where its owner says what a draft is; what points at its lines and its files hold it; the worker locks, judges again and compares versions.

## Taking back: again, the tick, the reason (unreleased, not tested)

- Pressable while something was left; the rest only with a tick; the typed reason on the run and in each record's history; a dropped asking says why. Step `im_0010`.

## Suppliers: whether the company was made (unreleased, not tested)

- The payables supplier load stores `company` and `made_company` on each row.

## A document made as its owner says (unreleased, not tested)

- Questions only a file answers (`file_asks`), and `FileTaken`: values changed, a line left out, text written on the record.

## The number a record had before (unreleased, not tested)

- A file must give what its record says it needs (`must(..., at="file")`); where that tells records apart it groups a document's rows.

## Daily work by file, and who reads a rule's name (unreleased, not tested)

- `ImportKind(daily=True)`: what follows is as if typed, no tick.
- A scheduled rule is named only to who may read its records or the automations; the others are counted.

## Scheduled automations are named before a load (unreleased, not tested)

- `ImportKind.makes`; the press of "Import" needs a tick where a rule on a schedule is switched on.

## Taking back in the worker, row by row (unreleased, not tested)

- Step `im_0009`: pressed, then carried out by the run's own work, with the outcome and reason of each row.
- A record's own lines are told by their link to it; judged in sets.
- Setting `undo.days` (90, 0 no limit).

## A whole document is asked before it is saved (unreleased, not tested)

- The owner's refusal names the line's row, in the check and again at the load.

## Loading starts nothing by itself (unreleased, not tested)

- D-1669: the writer runs marked as from a file; the page of a load says so.

## A file may still quote a billing account's reference (unreleased, not tested)

Where a computed column names a record, a staff file may name it by those words
or by its stored title, and either must fit exactly one record (D-1743).

## Layouts are at the front door (unreleased, not tested)

- `LAYOUTS_POINT` and `LayoutExample` are given by `dotmac_imports` itself.

## A checked file says what each good row will do (unreleased, not tested)

`ImportKind.tells`: asked in the checking run only, what it writes is thrown
away; the run page shows it before "Import".

## Keep a matching as a layout (unreleased, not tested)

- Columns matched by hand can be kept as a named layout on the match page, by
  who may change layouts. A name that is taken is refused.

## Unreleased

- A column layout can be retired and brought back; a retired one is not offered for a file (`im_0008`, not tested).
- Typed fields are read strictly (`dotmac_kernel.field_values`); an unclear
  value refuses its row. A file never sets approved, posted, paid or cleared.
- Workbooks (.xlsx, .xlsm) are read with the standard library only, with limits
  before and while reading; password and .xls files are refused.
- What is said once for the whole file (`FileChoice`), a heading row, per-kind
  row limits, a money kind is all-or-nothing, a label on every field.
- `do_next_step` carries a run forward, one step at a time.
- The engine's savepoints are the Kernel's `conflict_savepoint`, so it works
  inside a host's command boundary.
- Migration `im_0005_file_choices`; needs kernel 0.1.0a115.
- Old-format .xls is read with the optional extra `xls` (xlrd), to the same
  limits and strict reading; a workbook's macros are not kept.
- A workbook is read in a process of its own, refused beyond 512 MB or 40
  seconds; its CSV is at most 20 MB and reading stops at the kind's row limit.
  No original is given back to anyone.
- A run keeps the audience it was made as; another audience cannot open it,
  and linked records are looked up as that audience.
- Nothing is stored of a refused upload; an upload never matched is ended after
  the days files are kept; both files of a workbook are let go.
- Rejected rows name their columns by the kind's fields. Private and unmatched
  columns go to the sender alone.
- A person who names no audience is refused, a bare party record included.
- A money field names its currency or its currency field. A currency that is
  empty or not registered refuses its row; an application registers others.
- A kept workbook also records the checksum of the bytes as they were sent.
- Pages under `/imports`: list, upload, match, check, result, rejected rows,
  template. The application contributes one `ImportHost` to `imports.host`;
  without it the app does not start. Needs `dotmac-files` and `dotmac-ui`.
- The file is kept on the run and released after `files.keep_days` (90).
- A field of a data object is importable only when marked `LOAD`. A linked
  record is named by its title or code, found with the person's own rights
  among the records that may be newly chosen.
- A money import may state a file total (`FileChoice.total_of`) that the lines
  must add up to.
Breaking. No compatibility layer: the old entry points are changed, not kept.

- A CSV whose quotation marks do not add up is refused, naming the line where the
  row starts. A quote that was never closed used to swallow the rows after it.
- `read_csv` reads a whole CSV without a run: rows with the line they start on,
  separator given or found.
- One declaration per kind (`ImportKind`), contributed to the `imports.kinds`
  extension point. `RowValidator`, `RowApplier` and the `fields` / `validator` /
  `applier` arguments are gone.
- Every entry point takes an `ImportCaller` and checks rights, tenant and run
  ownership, in workers too. New permission `imports.runs.see_all`.
- Two modes, fixed before the trial: all-or-nothing (default, one transaction,
  row limit setting) and good rows (only where the kind permits it).
- `promote` returns the run and any earlier import of the same file that saved
  records.
- `mark_failed` and `fail_atomic_apply` are gone. New `assign_work` and
  `give_up_run` (workers only) end a run whose job has given up.
- A starter's lost right ends the run `right_removed` instead of raising.
- `claim_partition` raises `PartitionHeld` when the remaining work is leased.
- A settings page for the row limit; new permissions `imports.settings.read`
  and `imports.settings.manage`.
- A real import takes over every refusal of its trial. Cancelling a trial waits
  for the group being checked. Records the trial refused are not locked;
  `locks` and `acquire` must not create or change data.
- A trial saves only outcomes; a kind's code cannot end the transaction.
- File claim, record identity, declared lock order, bounded deadlock retry.
- Cancelling; new states `cancelled` and `completed_with_errors`.
- Migration `im_0002_modes_cancel_claims`; requires `tenant_settings.v1`.
- A run keeps the headings no field takes, and each row and `error_row` carry the
  row a spreadsheet shows. `ImportRecord.source_rows` gives it to a kind.
- The all-or-nothing limit is now 300 rows; good rows are limited to 5000
  (`good_rows.max_rows`), in parts too.
- Migration `im_0003_run_memory`.
- Migration `im_0004_tenant_settings` declares `tenant_settings.v1`, which
  reading the import limits needs. It changes no table.
- `get_run`, `create_dry_run` and `promote` return an `ImportRunView`, a copy
  for the reader, not the stored `ImportRun`.
- A kind may declare `show_reason`; every reading applies it.
- `earlier_imports` returns `EarlierImports`; it and `Promotion` name only what
  the reader may open, plus `loaded_before`. A refused second start names no run.
- New `list_runs`, `get_run_rows` and `RunState`; new setting
  `no_progress.after_minutes`.
- `list_runs` filters by when the check was made; `WORK_GAVE_UP_CODES` is
  exported. Reasons joined from several are never cut.
- An import's view leaves out the id of a check the reader may not open. A run
  of a kind that is not installed is "not found" to who may not open it.

## 0.2.0a2 — 2026-11-03

Fresh allocation (pyproject, `__version__` and manifest agree); released
`0.2.0a1` and `im_0001_import_runs` remain immutable. Kernel floor unchanged
(`>=0.1.0a56`). No migration, no model change.

- **Partition-manifest loader** (`dotmac_imports.partition_manifest`): a
  generated manifest file listing partition objects with SHA-256 digests becomes
  `PartitionDescriptor` values and is registered through the existing
  `register_partition_plan` (new `register_manifest_plan`). Leases, expiring
  claims, checkpoints, claimed-partition settlement and the `RowApplier` port
  are reused unchanged. No domain vocabulary.
- **Format `dotmac.imports.partition-manifest` version 1** (UTF-8 JSON, closed
  members, documented in the README and module docstring) carries the run's
  source identity, the ordered partitions (`ordinal`, `start_row`, `row_count`,
  `file_id`, `byte_size`, `checksum_sha256`) and a `manifest_sha256` over the
  canonical form of everything else.
- **Refused, never interpreted:** unknown format or version, unknown or missing
  members, repeated JSON keys, duplicate partition ordinal or file id, non-
  canonical UUIDs or digests, non-contiguous ranges, partitions out of ordinal
  order, a digest that does not match the document, a digest that does not match
  a caller-pinned `expected_sha256`, and a document over 16 MiB or 100,000
  partitions. A manifest for another source is a `SourceMismatch`.
- `verify_manifest_partitions` streams each stored object (no session) and
  proves size and SHA-256. `render_partition_manifest` emits the canonical form
  for generators. `load_partition_manifest` reads a bounded file without echoing
  its path.
- Registration is idempotent: identical redelivery returns the existing plan; a
  different plan for the run is refused as immutable (existing contract).
- Corrects the `0.2.0a1` heading below: it was released (tag
  `dotmac-imports-v0.2.0a1`) and had been mislabelled "unreleased".

## 0.2.0a1 — 2026-10-15

- Replace domain computation with a private batched Rust extension behind the existing Python API.
- Ship a platform-specific CPython wheel and a complete locked native source archive.
- Keep authorization, persistence, transactions and audit with their existing Python owners.


## 0.1.0a2 — 2026-08-13

Declares the database EFFECTS this lineage needs instead of naming a foreign
revision (ADR-0006 D1 amendment).

### Changed

- Adds the large-CSV execution lane: two-pass streaming partition creation,
  immutable partition descriptors and checksums, atomic expiring worker claims,
  bounded validation/apply entry points, and completion checkpoints settled
  with row outcomes. `dotmac-files` still owns every byte and product code still
  owns validation and mutation.
- Reads and verifies claimed partition bytes between the claim and settlement
  transactions, so storage I/O never holds a database lock. Settlement refuses
  an expired or replaced claim and rechecks its immutable source identity.
- Adds typed `RowSkipped` outcomes for valid rows that need no domain write and
  a tenant-scoped `get_run_outcomes` projection for row-for-row adopter parity;
  the projection exposes no imported values, domain result payloads or ORM rows.
- Exposes the installed Alembic lineage through the fleet-standard public
  `versions_dir()` locator. ERP is the named first adopter; release eligibility
  does not make it a proven contract consumer before its exact pin merges.
- `im_0001_import_runs` previously read
  `depends_on = ("0001_initial_tenant_schema",)`. That edge is true only in an
  assembly that runs the kernel lineage: ERP hosts `public.tenants` in its own
  lineage and can never run kernel `0001`, so the module was un-installable
  there for want of a foreign-key target. The manifest now declares
  `requires=("tenant_scope_catalog.v1", "module_database_roles.v1")`, the root
  resolves its `depends_on` from the assembly's bindings, and `upgrade()` proves
  both effects against the live catalog before any DDL.
- Kernel floor raised to `>=0.1.0a56`, the release that added the prerequisite
  contract. A kernel below it cannot import this manifest.


## 0.1.0a1 — unreleased

- Kernel floor `>=0.1.0a113`: the models declare their audit columns (`dotmac_kernel.audit_columns`).
First cut of the import-run ledger (ADR-0025). Extracted product-first from two
sources, because neither had the whole capability: the run/row/promotion
contract from `dotmac_sub`'s `import_runs` service and tables, the decoding,
alias resolution, auto-mapping and preview from `dotmac_erp`'s
`finance/import_export/base.py`.

- `contracts` — run and row status, `FieldSpec`/`FieldSet` (the domain's
  vocabulary, never the module's), `ColumnMapping`, `SourceDocument`,
  `RunProgress`, and the two ports `RowValidator` / `RowApplier`.
- `tabular` — CSV decoding with BOM tolerance, duplicate-heading refusal and a
  row ceiling; alias-based `auto_map`; `preview` that reports what is unmapped
  and what is missing rather than refusing.
- `models` — `import_runs` and `import_run_rows` in `mod_imports`, both
  tenant-scoped with FORCEd RLS; row values are represented by a SHA-256
  fingerprint rather than copied into a second retention surface.
- `service` — `create_dry_run`, `validate_next_chunk` (no applier parameter),
  `promote` (checksum-verified, uniquely constrained), `apply_next_chunk`, and
  typed `mark_failed`. Each processing call locks and advances one durable
  chunk from independently verified raw bytes; running runs resume and
  completed re-delivery is a no-op.
- expected domain refusals use bounded `ImportIssue` / `RowRejected` detail;
  unexpected exceptions escape and roll back the attempted chunk rather than
  leaking raw exception text into the ledger.
- CSV rows wider than their header are rejected instead of silently truncated.

Three source defects deliberately not inherited: a dry run that could reach a
writer, domain foreign keys on the shared row table, and the uploaded payload
stored inline in a `Text` column.

XLSX/XLS decoding is not in this release; `SourceLayout.XLSX` is declarable and
`decode` refuses it. No proven product consumer yet — the dossier remains
`audit-complete` until ERP's exact pin and shadow cutover merge.
