# Changelog — dotmac-files

## Storage on this computer in one call (unreleased, not tested)

- `install_local_storage(directory, restored_copy="")`.

## What makes these records (unreleased, not tested)

- `file_place` declares `made_by=`.
  Declarations only: no right, road or write changes.

## The open days are the company's (unreleased, not tested)

- D-1874: the record behind a file is looked up with the asker's session, so a
  day in that look-up is the company's.

## Actions that always ended in an error (unreleased, not tested)

- D-1821: a missing file can be written back.

## Staff and outsider file names at the front door (unreleased, not tested)

- `STAFF_FILES`, `allow_sending`, `attachment_ref`, `move_staff_file`,
  `staff_waiting`, `OutsiderLimit`, `receive`. No behaviour change.

## Is it still there (E76, D-1385, D-1670; unreleased, not tested)

- fi_0013: when each file was last checked, said lost and why; what each storage's check found.
- A daily job `files.check_kept` reads files in turn, compares size and sha256, keeps nothing. Before marking, files known to be there are read; if none is, nothing is marked until a person says on the health page that the storage is right. Six settings.
- State `damaged`. A missing or damaged file that is opened is read first; an unused one still goes by its keeping time. A file the storage lost is named on the page and to another application as not available now, never as removed.
- Files list: Checked, Not found since, Said lost, Belongs to; Try again, It's lost, Put back. New right `files.files.look_after`.
- Put back takes the recorded content from a restored copy that can only be read (`name_restored_copy`).

## Files another application sends (unreleased, not tested)

A use `files.received`: listed on the record's page, seen with the record, never
taken away there, and handed on with `move` like a file a person added. The road
answers what a published list may send.
## Listing the chosen bucket (unreleased, not tested)

- It failed on a method the database runtime does not have.

## One code, one storage (unreleased, not tested)

- `install_storage` refuses two different storages of one code; the last one used to win silently.
## Rights a page looks up (unreleased, not tested)

- D-1453: a page looks up the rights its own code and its boxes ask (the start check's findings).

## Names in the list of all files (unreleased, not tested)

- The list of all files, and its data, read "private file" for a name the
  record's own rule refuses this person. The list is no longer searched by name.
## For modules that take files from outside (unreleased, not tested)

`outsider_use` is public at the front door.

## Private records on other roads (unreleased, not tested)

The files list and dataset leave out the files of a private record the reader
may not know.
## Keeping times of files (unreleased, not tested)

- "Keeping times of files": the three kinds staff and people add to records say
  how many months an unused one is kept (0, the start: always). The clean-up
  also needs "delete the bytes" on, and leaves what a legal hold covers or the
  recycle bin has.

## Shown to (unreleased, not tested)

- Names and downloads of a record's files ask the record's `file_rights` too (D-949; not tested).
- Staff say on a record's page who besides staff a file is shown to.

## Files from outside (unreleased, not tested)

- `dotmac_files.outsiders`: the one strict road for a file sent by somebody
  outside the organisation (ownership checked again under the lock, type by
  content, small limits, no name of theirs kept, download only).

## Storage through a connection (unreleased, not tested)

- `S3StorageProvider` is removed. `ConnectedStorageProvider` uses the bucket
  chosen on the integrator's connections page; the application passes the client.

## Unreleased

- A file in a connected bucket is read and deleted at the connection it was
  written to (`fi_0012`, D-663, not tested).
- A file on a record can be marked for audiences besides staff
  (`mark_file_for`); `may_see_file_as` answers them only for a marked file on a
  record shown to them (`fi_0011_marked_for`). Unmarked is closed.
- The files list has "Share" (`files.files.share`) to mark or close a file for
  customers or resellers; the portal lists and downloads marked files.

- The module carries its own screens: the files list, declared once and drawn
  by the shared list pages, and the download route. `dotmac_files.bin` is
  composed beside `records` and moves files to the recycle bin (`fi_0010`).
- The tables are described with the definition words.
- `fi_0009`: a file may belong to several records (`attach_file(shared=True)`)
  and is held until the last lets go; `replace_file` keeps earlier versions,
  `release_file_link` lets them go with the current one.
- Whoever may see a record may see its files and nobody else: modules declare
  `RecordFiles`, `may_see_file` answers; a use may ask a right or check on top.
- Deleting bytes is off until switched on per use (`<use>.purge`,
  `purge_without_use`); links and holds are asked again before bytes go.
- SVG (only where a use names it, script-free) and ICO; HTML is recorded for
  existing files and never uploaded.
- Storage for new uploads is a setting (`storage_provider`); an S3 provider.

- `runner_rights.files_part`: stored files of the named uses only, for a
  limited runner login.

- `DeclaredFileStore.read_target` refuses a file of another use (`WrongFileUse`),
  as `hold` and `discard` do. A file stored with no use (before uses) is no
  longer read through a declared store; take it over first.

- `FileUse.csv_max_rows` (default 100,000, as before): the most lines a stored
  CSV of one use may have.

- Clean-up stops after 100 failed deletions in a row, and looks at no more than
  about 1,000 kept files a run, continuing further on in the next.
- `fi_0008` publishes `record_file_ids`, the `tenant_record_files.v1` effect,
  so the recycle bin finds a record's files without reading this schema.
- The settings derived from a file use carry a description.
- One job, `file_cleanup`, deletes the stored bytes of files marked for
  deletion and records the purge; its schedule is fixed, and an operator can
  still pause it. The application calls
  `install_storage` once, with its limit per run (this replaces
  `bind_file_providers`). It never marks a file a declared column still holds.
  Needs durable timers to run, and the next kernel.
- `active_link` is exported.
- A column that stores a file's id says so with
  `info={"file_reference": True}`; `request_deletion_if_unreferenced` keeps a file
  such a column still holds.

## 0.1.0a8 — allocated source candidate, not yet published

- Declares the `files.stored` dataset and the permission `files.files.read`.
- Declared file uses: a calling module declares types and size per use with
  `register_file_uses`; an administrator changes them as settings in the `files`
  domain; `file_policy` resolves what is in force.
- Content checks: complete images and PDFs, an image pixel limit, a CSV check
  (encoding, formula cells, rows and columns), JSON, audio and video. A
  one-column or single-line CSV, and one with a character cut at the 8192-byte
  sample, is no longer refused.
- Take over existing files by fingerprint (`fingerprint_existing`,
  `take_over_file`); the original is never copied or deleted.
- Holds (`place_hold`, `release_hold`); `request_deletion` raises `FileHeld`.
- Clean-up of unused files of uses that declare an age, as the `file_cleanup`
  job. The application binds providers with `bind_file_providers`.
- The brand file class (`file_store.BrandFileStore`) is removed. Use
  `DeclaredFileStore(provider, use_code)` with a declared `FileUse`; a logo use
  declares `check_content=False` and `tenant_only=True`.
- `DeclaredFileStore.hold` places a hold on a file of its use.
- `DeclaredFileStore.discard` marks a file of its use for deletion.
- `file_read_targets` and `read_files` give a module the verified bytes of files
  of one declared use, within a total size limit.
- Purging a taken-over row is audited (`files.file.original_retained`), and
  `purge_pending_deletions`, the clean-up job and `retained_originals` name the
  originals that still exist. `delete_object` now returns whether it deleted.
- Additive migrations `fi_0005_uses_holds_takeover`, `fi_0006_platform_audit`
  and `fi_0007_tenant_audit`; the tenant plane now needs `tenant_settings.v1` and
  `tenant_audit_log.v1`, the platform plane `platform_audit_log.v1`, and the
  kernel floor is `0.1.0a113`.
- `LocalDiskStorageProvider` reads any visible file name, not only ASCII ones.
- Record who uploaded a file (`uploaded_by` on `prepare_upload` and
  `PreparedFile`, additive migration `fi_0004_uploader`; existing files stay
  empty) and add `require_uploader`.
- Add file links: `attach_file`, `list_file_links` and `release_file_link`
  record which record uses a file (additive migration `fi_0003_file_links`,
  one table per installed plane). A file has at most one unreleased link, and
  `request_deletion` now refuses it with `FileInUse`. Locked reads now refresh
  a row already held by the session. Apps must run `fi_0003` before using this
  version.
- Add `LocalDiskStorageProvider`, for single-host deployments and tests.
- Add a scoped, verified read. `verified_read_target` is the database phase:
  it refuses anything but a UUID or canonical hyphenated UUID text before any
  query (paths, URLs, URNs and other alternate forms are `InvalidFileRef`) and
  loads only from the requested scope. `read_verified` is the persistence-free
  provider phase: the target must carry the requested scope and the exact
  trusted `<scope prefix><file id>` key (`ForeignScopeFile` otherwise); at most
  `limit + 1` bytes are ever requested, so an oversize object is refused
  without being buffered (`ReadLimitExceeded`); the bytes must equal the
  recorded size and sha256 and their content-detected media type must equal the
  recorded type (`IntegrityMismatch`), and may be constrained to
  `allowed_media_types` (`ReadTypeNotAllowed`). Returns `VerifiedFile`.
  `allowed_media_types` is required, and a provider returning more bytes than
  requested is refused. `VerifiedFile.checksum_sha256` keeps the row's
  `sha256:<hex>` format (document-rendering's logo asset uses bare hex).
  Authorization stays with the domain. Additive: no migration, no change to
  upload, download, deletion or reconciliation.

## 0.1.0a7 — allocated source candidate, not yet published

- Recognise HEIC/HEIF photos and RTF documents by content signature:
  ``.heic``/``.heif`` via the ISO-BMFF ``ftyp`` major brand (HEIC
  brands as ``image/heic``, ``mif1``/``mif2``/``msf1`` as
  ``image/heif``; other BMFF brands such as MP4 ``isom`` and AVIF stay
  unsupported), and ``.rtf`` via the ``{\rtf`` header as
  ``application/rtf`` (checked before the plain-text fallback, which
  would otherwise claim RTF bodies). Required by the ERP fleet
  attachment and HR handbook cutovers, whose legacy policies admit
  these types.

## 0.1.0a6 — allocated source candidate, not yet published

- Recognise Word and plain-text uploads by content signature: legacy
  ``.doc`` (OLE ``WordDocument`` stream) as ``application/msword``,
  ``.docx`` (OOXML ``word/document.xml``) as the wordprocessingml type,
  generic ``.zip`` archives as ``application/zip`` (OOXML payloads are
  still classified as their document types, never as plain zip), and
  UTF-8 ``.txt`` as ``text/plain``. Required by ERP finance/support
  attachment cutovers, whose legacy policies admit these types.

- Add a one-key reviewed-orphan operation that checks the live provider
  identity, authoritative references, exact object presence and object age
  before deleting. It returns a typed outcome for the product's durable run
  record; plan authorization and auditing remain product responsibilities.
- Reject an out-of-scope or duplicate exact-key provider listing and naive
  timestamps. The caller's reference read must close its transaction before
  the provider call.

## 0.1.0a4 — tagged; release verification legacy-unverified

Names the engine-free `conflict_savepoint` repair's changed importable source
as a version distinct from a3, so one released version does not name two
importable surfaces. The annotated `dotmac-files-v0.1.0a4` tag exists, but
`docs/inventories/module-release-legacy-unverified.json` still lists it as
legacy-unverified; no producer-owned verification row is checked in.

### Changed

- `service.py` now imports `conflict_savepoint` from `dotmac_kernel.transactions`
  instead of `dotmac_kernel.db`.
- Kernel floor raised to `>=0.1.0a98`, the release that carries
  `dotmac_kernel.transactions.conflict_savepoint`.

## 0.1.0a3 — 2026-08-18

Makes the released dual-plane lineage explicitly tenant-selectable for the
deferred ERP cohort and Academy without changing the published `fi_0001` bytes
or claiming either as a current consumer.

### Changed

- The manifest supports TENANT and TENANT+PLATFORM installations. PLATFORM-only
  remains refused because no named adopter needs it and the released root needs
  the tenant catalogue.
- New `fi_0002_selectable_planes` consumes the assembly's ADR-0028 selection.
  A TENANT installation locks the historical platform table, refuses if it has
  any row, and drops it only while still holding that lock. The full selection
  preserves the a2 catalogue unchanged.
- Kernel floor raised to `>=0.1.0a61`, the first release carrying the explicit
  module-plane selection surface this manifest and migration consume.
- Adds `dotmac_files.versions_dir()` and the matching migrations-submodule
  export, so an independently installed ERP or Academy wheel can compose the
  `fi` lineage without knowing the package's private filesystem layout.

## 0.1.0a2 — 2026-08-13

Declares the database EFFECTS this lineage needs instead of naming a foreign
revision (ADR-0006 D1 amendment).

### Changed

- `fi_0001_stored_files` previously read
  `depends_on = ("0001_initial_tenant_schema",)`. That edge is true only in an
  assembly that runs the kernel lineage: ERP hosts `public.tenants` in its own
  lineage and can never run kernel `0001`, so the module was un-installable
  there for want of a foreign-key target. The manifest now declares
  `requires=("tenant_scope_catalog.v1", "module_database_roles.v1")`, the root
  resolves its `depends_on` from the assembly's bindings, and `upgrade()` proves
  both effects against the live catalog before any DDL.
- Kernel floor raised to `>=0.1.0a56`, the release that added the prerequisite
  contract. A kernel below it cannot import this manifest.


## 0.1.0a1 — 2026-08-13

- Adds streamed admission with size, extension, declared-type, and detected
  content checks for PDF, CSV, `.xls`, `.xlsx`, PNG, JPEG, GIF, and WebP.
- Adds the provider-neutral immutable-object contract and typed failures.
- Adds explicit tenant `mod_files.stored_files` and platform
  `mod_files.platform_stored_files` planes in one independent `fi` lineage.
  Tenant rows use forced RLS; platform rows have no tenant column or RLS and
  are revoked from `app_user` (ADR-0023).
- Shares one persistence-free physical engine across both planes, selected by
  required `TenantScope` or `PlatformScope` values with non-overlapping object
  prefixes.
- Excludes domain attachment relations and import/document parsing by design
  (ADR-0022).
