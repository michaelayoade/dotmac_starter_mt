# dotmac-imports

The durable record of a bulk import: which document, which rows, what happened
to each one — and nothing about what any of it meant.

Decision: [ADR-0025](../../docs/adr/0025-imports-own-the-run-not-what-a-row-means.md).
Product-first evidence: [`imports-sources.md`](../../docs/inventories/imports-sources.md).

## What it owns

- the run lifecycle `pending → running → dry_run_ready → completed |
  completed_with_errors | failed | cancelled`;
- the mode of a run, chosen before the trial and never changed;
- the permission, tenant and ownership check at every entry point, workers
  included;
- one-shot promotion of a validated dry run into an apply run;
- one minimised row record per input line: `ok | error | skipped`, a row
  fingerprint, bounded safe error detail, and an opaque result;
- repeats: one claim per file being applied, a warning for a file already
  imported, and no record made twice;
- cancelling;
- CSV decoding, alias-based column resolution, auto-mapping and preview;
- resumability, and a large-CSV lane with bounded immutable partitions and
  expiring worker claims.

## What it does not own

The importing domain owns the field vocabulary, the validation, the mutation,
and any reversal of it. `dotmac-files` owns the bytes. This module never writes
a domain row, never resolves a foreign entity, and holds no foreign key into a
domain table — if a domain needs the back-reference it stores the run and row
ids on its own row.

## Declaring a kind of import

A module states each kind once and contributes it to the `imports.kinds`
extension point of this module's manifest (it lists `imports` in its
`dependencies`):

```python
RECEIPTS = ImportKind(
    code="widgets.receipts",
    name="Receipts",
    permission="widgets.records.import",       # a declared permission
    fields=FieldSet((FieldSpec("reference", required=True),
                     FieldSpec("amount", write_permission="widgets.amounts.set"))),
    check=check_record,        # (context, record) -> issues
    write=write_record,        # (context, record) -> opaque result
    identity=record_identity,  # (record) -> str, or None when uncertain
    exists=already_there,      # (context, record) -> bool
    record_key=("reference",), # rows sharing these values are one record
    check_file=None,           # optional check over every record at once
    locks=account_locks,       # optional lock names, taken in sorted order
    good_rows_permitted=False,
)
manifest = ModuleManifest(..., dependencies=("imports",),
                          contributions=(Contribution("imports.kinds", RECEIPTS),))
```

A trial is handed `kind.checking()`, which has no writer and no locks, so it
cannot reach a mutation. A record whose identity is uncertain is an error. A
record already there is skipped, never made again. A second record with the same
identity in one file is an error, also when the two are in different partitions:
when the last partition of a trial is settled every repeat but the lowest row is
refused, and the real import takes those refusals over.

A trial saves nothing but its outcomes. Whatever `check`, `exists`, `identity`
or `check_file` write is rolled back. In a real import a refused record leaves
nothing behind, its check included. None of a kind's code may commit, roll back
or begin a transaction, by session, connection or SQL text; it is refused before
it reaches the database. A commit made straight on the database driver cannot be
prevented; the engine finds it afterwards and fails the run.

`check`, `check_file`, `exists` and `identity` must not write: an all-or-nothing
import keeps what the check of a skipped record wrote. The guard catches mistakes
in our own modules, not deliberate evasion: a commit hidden behind nested SQL
comments, or a raw `ROLLBACK TO` the engine's savepoint, is not refused
beforehand. A `PreparedPartition` comes only from `read_claimed_partition`.

The real import takes over every refusal of its trial, with the trial's code and
message; such a record is neither checked nor written again.

## Who may do what

Every call takes an `ImportCaller(tenant_id, person_id, people)`. `people` is
the application's way of reading a person afresh, so a right taken away stops a
worker. A caller needs the kind's right and every stricter field right. A run is
open to the person who started it and to holders of `imports.runs.see_all`, and
processing also requires that the starter still holds the rights. A caller
without rights is refused and changes nothing. Read-only access is not a lost
right: a read-only caller is refused and the run goes on. When it is the starter's right
that is gone, the processing call ends the run `failed` with `right_removed` and
returns; it does not raise.

## The two modes

`ALL_OR_NOTHING` (the default) applies the whole file in one transaction inside
one savepoint. Any refusal undoes every write, message and number, and the run is
then marked failed with the row, field and reason. An unexpected error does the
same in a new transaction, after checking the run is still as this worker left
it. The writer may not commit or roll back; messages go through the outbox.
Declared locks are taken first, before any writer takes a number from a series:
a kind's own row locks (`acquire`) in name order, then 256 fixed advisory
buckets, in bucket order, for default lock names and record identities, so the
number of locks does not grow with the file: at most 512 in one transaction.
The buckets of lock names are shared by all kinds of a tenant, since two kinds
may lock the same account, and are taken first; each kind has its own buckets for
record identities. Two records in one bucket only wait for each other. A large
file takes nearly every bucket, so two large imports of the same kind wait for
each other; that is accepted. `locks` and `acquire` must not create or change
data: a lock on something that does not exist yet uses the default lock name.
In good rows, records the trial refused are not passed to them. Locks require `read committed`. A deadlock retries the whole
transaction a bounded number of times. A lost connection is not recorded as the
run's result, so another attempt can take over. The tenant settings `imports` / `all_or_nothing.max_rows` (default 300) and
`good_rows.max_rows` (default 5000) limit the rows of each mode; a larger file
is refused naming the limit. The limit is decided at the check of the file
and at `promote`; no worker checks it again. They are on the Imports settings page
(`imports.settings.read` / `imports.settings.manage`).

`GOOD_ROWS` is allowed only where the kind permits it. A trial with refusals may
be promoted. Records are saved in groups or partitions, a record is saved whole
or not at all and is never split between partitions, and the run ends
`completed_with_errors` if any record was refused, otherwise `completed`. A kind
with a whole-file check or numbers of its own cannot be partitioned.

## What a run remembers

`ImportRun.unused_columns` holds the headings no field takes, once the file has
been read. `ImportRowOutcome.source_row`, `ImportRecord.source_rows` and the
run's `error_row` give the row a spreadsheet shows: the heading is row 1, empty
rows count, and a cell with line breaks stays one row. A part holds only the
file's own columns: pass `PartitionPayload.source_rows` to its
`PartitionDescriptor`, or its rows show no number. A partition manifest carries
no numbers.

## Cancelling

A run being checked or waiting can be cancelled. Cancelling a trial waits for the
group being checked, so a trial asked to stop never ends as ready. Cancelling a
real import never waits. An all-or-nothing apply that has started cannot be
cancelled. A good-rows run records the request separately from the run's
lock: no new group or partition starts, the present one finishes, and the run
ends `cancelled` showing what was saved. A late worker cannot reopen it. If the
last group was already saved, the run stays `completed`.

## Background jobs and giving up

No run may stay unfinished with nobody able to end it. When the application
queues a job for a run, it calls `assign_work(db, caller, run_id=...,
work_id=...)` in the same transaction; all tasks of one job share the id. When
the job runner gives up on that job it calls:

```python
give_up_run(db, tenant_id=tenant_id, run_id=run_id, work_id=work_id,
            reason=ImportIssue("worker_failed", "the job was given up"))
```

**For workers only.** It asks no person's right and does not need the kind to be
installed, so no page or API may call it. It acts only while the run is
unfinished and `work_id` is still the run's, and otherwise returns `False`;
calling it twice is harmless. The file is released; saved records and counts
stay, and for a good-rows import the reason says records may have been saved.
This is also how a dead all-or-nothing import is ended.

## What a person is shown

Readings return copies for the reader (`ImportRunView`), never the stored run.

- `list_runs(db, caller, states=(), kind=None, created_from=None,
  created_before=None, limit=50, offset=0)`: newest first, one line per check
  with its import. Who may see a line is decided in the query, so a page is
  never short. Where someone else imported a check, its owner sees the check as
  `imported` and nothing of the import.
- `get_run` for one run, `get_run_rows` for a page of its rows, by outcome if
  asked, in row order; `get_run_outcomes` for every row.
- `RunState` is the word a person is told, decided in one place for the list,
  its filter and a single run. A waiting or running run that nothing changed for
  `no_progress.after_minutes` is `no_progress`. A job that gives a run up uses `WORK_GAVE_UP_CODES`.
- The id of a check the reader may not open is left out of an import's view.
- `earlier_imports` and `promote` say whether the file was loaded before, and
  name only the earlier imports the reader may open.

A kind whose reasons hold what not everyone may see declares
`show_reason(db, caller)`, returning how one reason is shown to that reader. It
is applied by the reader's rights now, in every reading; stored text and the
engine's own steps are not affected.

The file's rows (sample values in column matching) are for the person who
started the import only; `preview` takes no caller, so a page must check that.

## Shape of a use

```python
columns, rows = decode(payload, source=source)       # bytes from dotmac-files
plan = preview(columns, rows, get_kind(code).fields) # operator confirms
run = create_dry_run(db, caller, kind=code, source=source,
                     mapping=plan.mapping, mode=ImportMode.ALL_OR_NOTHING)
db.commit()
while not validate_next_chunk(db, caller, run_id=run.id, data=payload).is_complete:
    db.commit()                                      # caller owns the transaction
db.commit()

promoted = promote(db, caller, run_id=run.id, source=source)
promoted.earlier                                     # warning: same file before
db.commit()

# all-or-nothing: the engine needs the application's transaction boundary
run_atomic_apply(transaction, caller, run_id=promoted.run.id, data=payload)
# good rows: one group per caller-owned transaction
while not apply_next_chunk(db, caller, run_id=promoted.run.id,
                           data=payload).is_complete:
    db.commit()
```

`transaction` is a callable returning a context manager that yields a
tenant-bound session and commits on exit. Promotion re-checks the file identity
and recorded SHA-256, and every apply entry point hashes the raw bytes it
decodes.

## Large CSVs and parallel workers

The original lane remains deliberately simple for ordinary imports. For a
large CSV, `iter_csv_partitions(...)` first streams and verifies the original
file, then emits bounded `PartitionPayload` values. The application stores each
payload through `dotmac-files` and calls `register_partition_plan(...)` with
the returned immutable file ids, byte sizes and checksums. The module never
learns a storage path or provider.

Partitions belong to good-rows runs. `iter_csv_partitions(...,
record_columns=...)` keeps the rows of one record in one partition, and a plan
that splits a record is refused when it is settled.

Workers use three phases. `claim_partition(...)` runs in one short transaction;
it locks the run, so no partition starts after a stored cancel request, returns
one opaque lease, and the caller commits. It returns `None` when nothing is left
to do (commit then too: the call may have ended the run) and raises
`PartitionHeld(until)` while any partition is unfinished but none can be claimed:
it is leased, or a worker is still saving it past its lease. Try again after
`until`. Settlement refuses a claim that differs from its stored
partition. `read_claimed_partition(...)` accepts no session and verifies/decodes
only that bounded object outside every database transaction. Finally either
`validate_claimed_partition(...)` (which cannot write) or
`apply_claimed_partition(...)` locks and settles the prepared rows. An expired
lease may be replaced and the old prepared value cannot settle. Row effects,
outcomes and the completion checkpoint commit together. Promotion clones the
same descriptors into the apply run, so validated partitions cannot be silently
replaced.

A check may raise the typed `RowSkipped` outcome for a valid record that needs
no write. The ledger retains a bounded safe reason, promotion remains possible,
and the writer is not called. That is distinct from `RowRejected`, which is a
refusal.

`get_run_outcomes(...)` returns an ordered, immutable projection of row number,
fingerprint and verdict for parity checks. Imported values, domain result
payloads and live ORM rows are deliberately absent from that surface.

The default partition is 200 rows and 8 MiB; both are explicit caller choices.
The package supplies claims, not a worker-count policy. Deployments can add
workers without putting scheduling or product vocabulary into this module.

## Partition manifests (0.2.0a2)

A producer that already wrote its bounded partition objects through
`dotmac-files` (for example a generated opening dataset) hands over one manifest
file instead of calling `iter_csv_partitions`. The loader turns it into the same
`PartitionDescriptor` plan:

```python
manifest = load_partition_manifest(path, expected_sha256=pinned_digest)  # required
verify_manifest_partitions(manifest, open_partition=open_by_file_id)  # no session
register_manifest_plan(db, caller, run_id=run.id, source=source, manifest=manifest)
db.commit()
# then the unchanged lane: claim_partition -> read_claimed_partition ->
# validate_claimed_partition / apply_claimed_partition
```

Format `dotmac.imports.partition-manifest`, version 1, UTF-8 JSON:

```json
{
  "format": "dotmac.imports.partition-manifest",
  "version": 1,
  "source": {"file_id": "<uuid>", "checksum_sha256": "<64 lowercase hex>"},
  "partitions": [
    {"ordinal": 0, "start_row": 0, "row_count": 200,
     "file_id": "<uuid>", "byte_size": 4096, "checksum_sha256": "<64 lowercase hex>"}
  ],
  "manifest_sha256": "<64 lowercase hex>"
}
```

- `manifest_sha256` is SHA-256 of the canonical JSON (sorted keys, `,` and `:`
  separators, ASCII-escaped, UTF-8) of every other top-level member. It detects
  corruption and partial edits; it does not authenticate the producer, since an
  editor can recompute it. Pass `expected_sha256` (obtained out of band) when
  tamper evidence is needed.
- Partitions are listed in ordinal order, contiguous from row 0, one file per
  partition. UUIDs are canonical lowercase; digests are lowercase hex.
- Closed format: unknown members, repeated keys, an unknown `format` or
  `version`, a duplicate ordinal or file id, or a digest mismatch is refused
  (`ManifestError`, `ManifestVersionUnsupported`, `ManifestDigestMismatch`).
  Version 1 never gains members; a new shape is a new version this release
  would refuse.
- `expected_sha256` is REQUIRED (keyword-only) on `parse_partition_manifest` and
  `load_partition_manifest`: the digest the operator approved, obtained out of
  band. `parse_partition_manifest_unpinned` exists for generators and tests only.
- `register_manifest_plan` does NOT stream-verify the stored objects. Run
  `verify_manifest_partitions` first for an early, whole-plan check; independently,
  `read_claimed_partition` re-verifies each partition's byte size and SHA-256 before
  decoding it, so a tampered object can never be validated or applied.
- The manifest's `source` must equal the run's source document. Registration
  stores nothing new: the plan is the existing immutable partition rows, so
  redelivering the same manifest is a no-op and a different plan is refused.
- The module learns no storage path, provider or domain meaning from a manifest.

## Transactions

No function here commits or rolls back the caller's session.
`run_atomic_apply` is the one entry point that opens transactions, through the
boundary the application passes in. `dotmac_kernel.db` stays the one
transaction authority.

A writer raises `RowRejected` with a typed, bounded, persistence-safe code and
message for an expected refusal. In a good-rows run it undoes that record only;
in an all-or-nothing run it undoes the file. Raw exception text is never copied
to the ledger. Row values are not retained — only fingerprints of the row and of
the record's identity — so `mod_imports` does not become a second store for
content owned by `dotmac-files`.

## Persistence

One tenant plane, schema `mod_imports`, lineage prefix `im`. `im_0002` adds the
mode, destination, sheet, file name, formats, file claim, error position, record
identity fingerprints, the background job id and cancel requests, and two
terminal states. `im_0003` adds
the unused headings, the original file, the apostrophe answer and each part's
spreadsheet rows, all empty for
earlier runs; its downgrade refuses while a run keeps an original file or an
unfinished run removes apostrophes. Runs written
under `im_0001` keep their rows: a run that saved as it went becomes `good_rows`,
the rest `all_or_nothing`. A half-saved run continues only if its kind permits
good rows, otherwise it ends `failed` with a reason on its next worker call. The
downgrade refuses while `cancelled` or `completed_with_errors` runs exist, while
an all-or-nothing import is unfinished, or while an unfinished run has a cancel
request. A trial that was still waiting for its partitions at the upgrade is
`all_or_nothing`, so its plan is refused: start it again. All
four tables carry `tenant_id NOT NULL`, tenant-composite identity and FORCEd RLS.
The assembly must provide `tenant_settings.v1`. No platform plane is declared.

## Release and adoption state

Version `0.1.0a2` is authorized for publication for the named ERP first
adopter. That release eligibility does not claim adoption: the dossier's
`contract_consumers` remains empty until ERP merges the exact registry lock,
composes the `im` lineage and completes the shadow cutover.

## Not in a2

XLSX/XLS decoding. `SourceLayout.XLSX` is declarable so a run records its true
layout, but `decode` refuses it. ERP's spreadsheet readers are the source to
port after the CSV cutover, with the library and parity tests that make them
provable, rather than as an untested optional extra.

Database extraction, PostgreSQL COPY and automatic partition-worker scaling are
also not in this release. The durable lane is ready for a real ERP pilot; those
optimisations require their own source evidence and measured cutover.

## Native computation candidate

The released `0.2.0a1` includes a private Rust `_native` extension behind the existing public Python API. Authorization, tenant isolation, transactions and persistence retain their current owners. Installing a matching wheel needs no compiler. Building from source requires the exact Rust and build-tool pins in the packaged `build.py`, plus a C linker; the source archive includes locked Cargo inputs. No Python computation fallback is installed. `0.2.0a2` is source-only until its own release dispatch.
