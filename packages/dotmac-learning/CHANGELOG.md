# Changelog — dotmac-learning

## Record buttons take the id they are handed (unreleased, not tested)

- D-1907: these ended in an error at every press: take down an announcement and add a department to it. No check, right or amount changes.

## Marks, bookmarks and notes name their own company's lesson (unreleased, not tested)

- D-1950 step `lr_0019_company_keys`: the six keys that named a lesson or course
  by its id alone now name it with the company. No row is rewritten; a row that
  doesn't fit stops the step with its reason.

## A printed day is the company's (unreleased, not tested)

- D-1880, D-1881: a day printed or taken from a stored moment is the company's
  (was world time). Ahead of world time, from 23:00 to 00:00 world time, it now
  says the next day. Files and records already made stay as they are.

## The open days are the company's (unreleased, not tested)

- D-1874: announcements for a person ask the company's day of employment. A
  certificate's validity ends at the company's midnight of the said day.

## The day and the kobo are the company's (unreleased, not tested)

- D-1874: a day is the company's, not the world's, in: _offer_skill,
  weekly_buckets. In a company ahead of world time, between midnight and one
  o'clock: a date of today is taken where it was refused as later than today
  (wider), and what ended yesterday counts as ended (narrower). Stored moments
  and days already stored stay as they are.

## The academy transfer writes recorded tables through the model (unreleased, not tested)

- D-1803: courses, activities, certificates, chapters, cohorts, tracks and class
  sessions are written one object each, and their history says "brought in by the
  transfer". No table is taken off the record. Other tables are written as before.
- Widening: the transfer can write these tables again.
- Narrowing: the tool must name its application (`install_host_application`) and
  its sign-in needs INSERT on the audit; rules of the record now judge these rows
  (a switched-off part refuses them); the destination must be at the current step.
- Still not working (D-1854): the transfer refuses a database at the current step,
  before any write, for columns added by lr_0014 and lr_0015.

## A removed lesson goes to the recycle bin (unreleased, not tested)

- D-1446: "Remove lesson" no longer deletes. The lesson goes to the shared
  recycle bin with its files and its place on the course, and can be brought
  back. New step `lr_0018_lesson_bin`; new link `learning_bin` (files, learning,
  records); learning now requires `record_removal.v1`. A removed lesson's number
  is free for another; bringing it back is then refused. Activities and question
  banks name a lesson by number and are not moved.
- `delete_chapter` takes `actor_id` and `now`, hands the lesson to the bin and
  refuses where there is none. The curriculum transfer refuses while a lesson of
  the company is in the bin.
- Widening: `records.bin.restore` brings a lesson back.
- Narrowing: a lesson stays when a learner opened it, an activity of its number
  is not retired, or work was handed in on one; without a recycle bin nothing is
  removed.

## Marks are fixed once somebody has handed in (unreleased, not tested)

- Narrowing: an activity's pass mark and weight can't be changed after the first
  submission, by anybody, through `patch_activity` or `update_activity` (so
  Change, "Pass mark and weight" and the API). Make a new activity for other
  ones. The trusted import's `stage_activity_patch` is as before, as for the
  scoring policy.

## Changes to activities and tracks are kept (unreleased, not tested)

- Activities and tracks have change history, as courses and classes do: what
  changed, by whom and when. No database step. Whoever writes them says who they
  are first (`set_audit_actor`, or a job); a write past the model is refused.
- Narrowing: the academy transfer's inserts into these two tables are now
  refused, as its inserts into courses and classes already are.
- A course added to or moved on a track is logged as the action pressed, without
  naming the course.

## A track takes more courses (unreleased, not tested)

- D-1794: "Add a course" and "Move a course" on the track, and its courses in
  order, through the module's own commands. Widening: `learning.track.change`
  adds a course to a track for a class that takes it (which puts it on offer to
  that class only) and changes the order (for every class on the track).

## Activities and tracks can be made (unreleased, not tested)

- New and Change on the lists of activities and tracks (D-1788), through the
  module's own commands. A new track is made for a training class with its first
  course, which is thereby on offer to the class. Widening:
  `learning.activity.change` makes and changes activities;
  `learning.track.change` makes tracks and changes their name and course order.
- The pass mark and the weight are asked by New and changed by "Pass mark and
  weight" on the activity, judged as a bank's import judges them.
- An activity's question bank and pinned version are not offered: they change by
  the bank's import and by repointing only.

## Announcements open for their readers (unreleased, not tested)

- D-1857: who reads an announcement is asked with sub-questions that name their column; who may not write announcements got an error on the list, page and file.

## The staff directory's part, said by learning (unreleased, not tested)

- The `people_learning` link is learning's own now: same code and answers.

## A phone push says the announcement's title (unreleased, not tested)

- A shipped push text, used only where push is turned on for the notice.

## Unreleased — source marker `0.1.0a6+dev`, no version allocated

- A retired activity is off a learner's dashboard, progress, deadlines and agenda, unless they had handed something in on it (not tested).
- Retiring or bringing back an activity counts again who is part way through its course; activities and tracks have their pack lines (not tested).
- A lesson a learner has read, bookmarked or noted is not removed: removal took their marks and notes with it (not tested).
- A withdrawn announcement is kept, no longer shown, instead of deleted (lr_0014) (not tested).

- Actions and records of the change history have names (manifest `words`); the
  kernel floor is the release that introduces them (`0.1.0a113`).

## 0.1.0a6 — allocated source candidate, not yet published

Add `lr_0012_completion_capability`: `mod_learning.recompute_completion_v1`
and `mod_learning.issue_certificate_v1`, SECURITY INVOKER SQL functions
(`search_path = pg_catalog, pg_temp`, every name qualified,
`REVOKE ALL FROM PUBLIC`, no grants) that are the single completion
recompute and certificate issuance writers for every result path (MCQ,
override, labs), with the Python owner paths' semantics. This retires the
dated dual-implementation exception named for this release: the Python
mirror in `completion`/`certificates` is deleted, and
`mod_learning.record_lab_result_v1` is replaced with a body that delegates
its recompute/certificate tail to `recompute_completion_v1` (signature,
grants and returned shape unchanged). Python `recompute_completion` and
`issue_certificate` keep their signatures and fact shapes and now delegate
to the functions on the caller's Session (flush first, targeted expire,
emissions rebuilt from the returned outcomes); certificate ineligibility
returns as an outcome so `CertificateNotEligible` raises without a SQL
transaction abort. Every role that calls these Python APIs (or the lab
API, whose invoker chain now reaches them) needs EXECUTE on both
functions; product composition grants it and Learning grants it to
nobody. New exports `COMPLETION_CAPABILITY` and `CERTIFICATE_CAPABILITY`
pin the identity signatures (603 root exports).

Storage is unchanged (28 tables, 298 fields); `lr_0001`–`lr_0011` bytes
are unchanged and the lineage head is `lr_0012`. Published 0.1.0a5
remains immutable: its publication is recorded by PR #980 (merge
`4369ea93`), tag `dotmac-learning-v0.1.0a5`; the a5 section below is
retained as its allocation-era record.

## 0.1.0a5 — allocated source candidate, not yet published

Add `lr_0011_lab_result_capability`: `mod_learning.record_lab_result_v1`, a
SECURITY INVOKER SQL function (`search_path = pg_catalog, pg_temp`, every
name qualified, `REVOKE ALL FROM PUBLIC`, no grants) that is the single lab
ledger writer — submission, score, optional events, completion recompute
and certificate issuance with the Python owner path's semantics, returning
the ledger ids plus ordered event outcomes
(`event_kinds`/`event_statuses`/`event_ids`). Python `record_lab_result`
keeps its signature and `ResultWrite` shape and now delegates to the
function on the caller's Session (flush first, targeted expire of the
touched completion/certificate/submission/score instances, emissions
rebuilt from the returned outcomes). The caller's role therefore needs
EXECUTE on the capability; product composition grants it and Learning
grants it to nobody. New export `LAB_RESULT_CAPABILITY` pins the identity
signature (601 root exports).

Completion recompute and certificate issuance are now implemented twice
(Python for MCQ/override, lr_0011 SQL for labs); see the dated exception in
`EXTRACTION.toml`. Storage is unchanged (28 tables, 298 fields);
`lr_0001`–`lr_0010` bytes are unchanged and the lineage head is `lr_0011`.
Hosted capability/parity tests are authored and unexecuted locally; hosted
qualification, publication, installation and Academy adoption remain
separate gates. Published 0.1.0a4 remains immutable: its publication is
recorded by PR #948 (merge `9ee4bdb4`); the a4 section below is retained
as its allocation-era record.

## 0.1.0a4 — allocated source candidate, not yet published

Add `CohortIntakePatch` and `patch_cohort_intake` for the two existing Academy
CLI cohort intake writes. Stage only selected bank UUID, time-limit minutes and
auto-accept threshold; explicit null clears and omission preserves. Missing or
cross-tenant cohorts and selected nonnull bank references refuse before any
patch assignment. Operator authorization, bank suitability, numeric policy,
messages and transaction completion remain product responsibilities. Existing
lookup autoflush remains; no explicit flush, commit or new transaction is added.

The three package version surfaces and workspace lock entry now declare a4.
The source has 600 root exports; storage, prerequisites and all migration bytes
are unchanged. Ten new tests are authored and unexecuted locally. Hosted
qualification, publication, installation and Academy caller retirement remain
separate gates. See [the dossier](../../docs/inventories/learning-cohort-intake-successor-2026-10-28.md).

Published 0.1.0a3 remains immutable: peeled tag 7f8f1e6646e531154450370e51dbede46723cc60, release run 40484794529, wheel SHA256 11a0393f7b43dc51618b1ff51fc90cfa1fda39da4c53bd75a22d08ae07428d0c.
Allocation-era notes below are historical; their publication-pending language
is superseded by that positive a3 publication record, without rewriting history.

## 0.1.0a3 — allocated source candidate, not yet published

This successor source is now allocated as `0.1.0a3`: `pyproject.toml`,
`dotmac_learning.__version__` and the module manifest move from the
`0.1.0a2+dev` PEP 440 local development marker (which allocated nothing) to
the bare successor `0.1.0a3`; the published `0.1.0a2` remains immutable and
unchanged. The source below — composable prerequisite conditions `lr_0008`,
composable policies `lr_0009`, versioned question banks `lr_0010` with
SnapshotV6 — merged in PR #923 at `cc4e5120` with hosted exact-head and
resulting-main CI green. Publication remains a separate release dispatch; no
tag, index entry, Academy adoption, backfill or writer retirement is claimed.
Exact installed-pair qualification and Academy adoption remain pending
separate gates. The `0.1.0a2` section below is retained as the historical record
for that candidate; where its counts or semantics conflict with this section,
this section governs the current source.

Current source facts (verified from the live tree): **28 tables and 298
persisted fields** in `mod_learning`, **598 root exports**, migration lineage
`lr_0001_learning` through `lr_0010_question_bank_versions` (single head
`lr_0010`), Kernel floor `>=0.1.0a106` unchanged.

### Composable prerequisites, policies and terms (Waves 0 + 1L)

- Prerequisites are composable tenant data, not hardcoded course lists:
  `CoursePrerequisite` carries a closed `condition_kind` catalog
  (`course_completed`, `certificate_held`, `course_grade_at_least`,
  `activity_passed`, `attempt_number_at_least`), typed-validated `params`, and a
  `group_key`; `Course.prerequisite_composition` is `all|any` across groups with
  ALL within a group. Defaults (`course_completed` / `g0` / `all`) reproduce the
  prior implicit-ALL behaviour exactly, and legacy `requires: []` declarations
  still parse to `course_completed` edges in `g0`/`all`. New exports:
  `PREREQUISITE_CONDITION_KINDS`, `PrerequisiteConditionDeclaration`.
  `unmet_prerequisites` keeps its `list[UUID]` shape as a derived projection of
  unmet course-scoped kinds; `require_course_open` denies on the internal unmet
  facts, so activity-only conditions still lock. Track gating is data
  (`Track.gating_mode`: `none|previous|all_previous`, default `previous`),
  evaluated in the same pass with the prior rule order preserved.
- Learner-visible policies are columns/terms with behaviour-preserving defaults:
  `Course.completion_fraction` (default `1.0`, in `(0,1]`), certificate
  `certificate_auto_issue` (default true) / `certificate_validity_days` (default
  NULL = never) with `Certificate.expires_at`, `Activity.scoring_policy`
  (`best|latest|first`, default `best`), `Activity.is_final` (default false,
  backfilled from the prior heuristic), `Activity.min_attempt_interval_seconds`
  (default `0`, range `0..2592000`), `CourseOffering.pacing_default_open`
  (default true) and `Cohort.auto_accept_below_action` (default `waitlisted`).
- Terms are explicit product-supplied inputs with no owner-side fallback:
  `FeedbackRevealTerms` (default map practice=immediate,
  graded=on_pass_or_exhausted, exam=never; `exam -> immediate` is refused as a
  bank-integrity invariant), `ProgressTrendTerms` (defaults 8/3/0.03),
  `CohortInsightTerms.half_fraction` (default `0.5`), `SuccessTerms`
  `enabled_rules`/`severity_by_rule` (defaults: all five rules enabled, current
  severities), and `CreateSessionCommand.promote_delivery_mode` (pass `True` to
  preserve the prior self-paced promotion). Learning owns no defaults beyond
  schema backfill mirrors; Academy Settings supply creation defaults at the
  composition call sites (Academy work, not in this candidate).

**Prospective-only warnings.** Changing `completion_fraction` writes only the
course row; stored completions change only when `recompute_completion` next runs
on a score write (lowering it can then complete a learner and, at the default,
issue a certificate). `scoring_policy` is read-time: a change affects the next
projection/recompute over existing scores, so `patch_activity`/`update_activity`
refuse a policy *change* on an activity with submissions; the raw
`stage_activity_patch` path is a documented trusted-import bypass of that guard.
Certificate validity applies only to certificates issued after it is set;
already-issued certificates are never rewritten and keep `expires_at` NULL.
The attempt cooldown applies only to admissions evaluated after the interval is
set above zero. A non-default `pacing_default_open` should be dry-run before
relying on it. None of these changes silently rewrites stored history at the
defaults.

### Question-bank system of record and SnapshotV6

- Additive `lr_0010` adds immutable `question_bank_versions`, the bank
  `current_version` pointer, and version pins on questions, activities and
  attempts, backfilling a published v1 per existing bank with a canonical
  content hash and pinning open attempts. The lifecycle is draft
  (create/copy/upsert/delete/discard) -> lint -> publish (lint-clean only,
  optimistic base-current check, never auto-repoints activities) -> explicit
  activity repoint -> retire. Attempts open, grade and read against their
  pinned bank version, with the historical NULL-version fallback retained for
  the frozen-import estate. Learner sittings use the key-free
  `sitting_questions` projection.
- YAML is now a transport format only: import lands **as a draft** (a UI draft
  is never overwritten; an untouched YAML draft is replaced only via the
  explicit replace flag; hash-equal content is a no-op; the document version
  field is ignored; import writes no Activity rows), and export produces the
  audited published document. The legacy destructive writers `load_bank` and
  `import_bank_with_activity` are fail-closed shims that raise
  `LegacyBankWriterRetired` without executing SQL.
- Prerequisite reconciliation now records row origin: it deletes or rewrites
  only `origin=yaml_import` rows and never rewrites app-authored (`origin=ui`)
  rows.
- `LearningSnapshotV6` (`export_snapshot_v6`/`import_snapshot_v6`/
  `verify_snapshot_v6`) is the current full transfer protocol: all 28 tables /
  298 fields, including every Wave 0/1L column, prerequisite origin and the
  bank-version pins. Frozen V1–V5 keep their original 7/14/21/23/27-table
  scopes and row contracts unchanged, and their export/verify paths **refuse**
  (rather than silently drop) when any column they do not carry holds a
  non-default value; default-only data remains transferable through them.

**Historical Git exposure.** Question-bank answer keys previously lived in Git
YAML. That exposure cannot be undone by deleting files, and no renewed secrecy
is claimed for that historical content: treat it as disclosed to anyone who has
had clone/fork access. This candidate records no answer content here; the
remediation is retiring and replacing exposed banks with newly authored items
(high-stakes banks first), not rewriting Git history.

### Breaking constructor/API changes (in-series, exhaustive)

Existing callers must be updated; there are no compatibility shims:

- `reveal_feedback(..., terms=...)` and `progress_overview(...,
  progress_trend=..., feedback_terms=...)` gain required keyword arguments;
  `timeline_for_person` threads the required feedback terms through.
- Required fields: `SuccessTerms.enabled_rules`/`severity_by_rule`,
  `CohortInsightTerms.half_fraction`, `BankActivityTerms`
  `new_activity_scoring_policy`/`new_activity_min_attempt_interval_seconds`,
  `CreateTrackCommand.gating_mode`, `CreateSessionCommand.promote_delivery_mode`
  (strict bool), `ManualImportHeader` four `new_course_*` policy fields, and
  `AdmissionObservation.min_attempt_interval_seconds`/`last_attempt_at`.
- Required `pacing_default_open` on `CreateTrackCommand`,
  `AddTrackCoursesCommand`, `BulkEnrollCommand` and
  `EnsureInvitationEnrollmentCommand`, and as a required keyword on
  `ensure_track_offerings`/`assign_enrollment_track` (written only when an
  offering is created).
- Terms-object tightening: `entitlement()` reads
  `min_attempt_interval_seconds` unconditionally, so a pre-candidate-shaped
  terms object raises `AttributeError` instead of being defaulted.
- `load_bank`/`import_bank_with_activity` raise `LegacyBankWriterRetired`;
  bank writes go through the draft/import-as-draft lifecycle with a trusted
  `BankAuditContext`. Changing an activity's pinned bank (including to `None`)
  through the reference patch/stage paths is refused; use the explicit repoint
  command.
- Additive, non-breaking: all new columns carry server defaults; appended
  defaulted fact fields (`CertificateFact.expires_at`, the `CourseFact`/
  `ActivityFact`/`TrackFact` policy fields, `Entitlement.next_allowed_at`); the
  optional `now` keyword on access reads; legacy `requires: []` parsing.

## 0.1.0a2 — allocated source candidate, not yet published

Current correction, 2026-10-19: `0.1.0a1` was published and remains immutable.
The numbered section below records historical preparation notes; its former
"Unreleased" and publication-pending statements are superseded here.
This successor is now allocated as `0.1.0a2` (formerly the `+dev`
source-qualification marker, which allocated nothing) and retains the
actual published Kernel floor `>=0.1.0a106`. Publication remains a separate
release dispatch; no tag or index entry is claimed by this allocation.

- Preserve the full 27-table/260-field domain and all 520 existing root exports;
  add five reads: course by slug, chapter by number, account cohort names,
  certificate lookup and instructor cohort lookup.
- Require product-supplied admission/bulk/invitation initial-state snapshots and
  a genuine tenant-bound account-presence relation for bulk enrollment; preserve
  existing authority and existing-row facts.
- Add required `SessionUpdate.audit_event_id` and success transition/segment
  message effect receipts carrying actual audit UUIDs from one execution.
- Prepare additive `lr_0007` to remove Enrollment role/status defaults; retain
  all six released migrations unchanged.

Shared composition, independent composed review, hosted source/migration suites
and exact installed-pair qualification remain pending. Academy caller retirement
and adoption are not claimed.

## 0.1.0a1 — Unreleased

- Prepare the Academy-derived seven-table result, progress, completion,
  certificate and event slice, with typed course/activity persistence.
- Preserve source ranking, attempt allocation, final-lab completion,
  certificate reuse and event semantics within the caller transaction.
- Add unit and real-migration PostgreSQL canaries for hosted qualification.
- Prepare caller-transaction snapshot import, current-state export and exact
  storage verification, preserving canonical JSONB text and float8 bits.

- Prepare seven further curriculum/reading tables in `lr_0002`, typed
  authoring/import/bank lifecycle commands and reading/annotation commands.
- Add an additive public surface preserving V1 names and bindings, plus V2
  fourteen-table transfer with 135 persisted fields and pre-insert FK closure.

The result and curriculum/reading source, V2 permission canaries and their public
integration have completed independent source review. The first slice has
matching hosted-generated metadata/lock, and the source PRs await hosted
qualification. The prepared twenty-one-table source still requires its reviewed
integration and hosted qualification. Registry publication, installed-package
execution, lossless Academy cutover/reversal and adoption remain incomplete.
No release artifact or deployment is claimed.

- Prepare participation storage in `lr_0003`, source-preserving roster/audience,
  tracks/access commands and full21/194-field V3 CURRENT transfer. Preserve
  V1/V2 scoped protocols and explicit fresh Enrollment identity translation.
- Port the existing pure exam engine/grader and their characterizations; the
  deterministic option shuffle retains its narrowly documented nonsecret RNG.
  All changes remain unpublished source pending hosted/installed qualification.
