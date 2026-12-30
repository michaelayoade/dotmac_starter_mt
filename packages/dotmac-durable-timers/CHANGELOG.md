# Changelog

## Which key the job runner takes (unreleased, not tested)

- The runner and its task processes take the private half of the app key where
  the application lists the integrator (`run.opens_passwords`), also while it is
  switched off. Before, a runner whose integrator was switched off was refused in
  production. The other side: an application that lists the integrator, has it off
  and mounts no private half for its runner is now refused.

## One harmless job, for a deploy (unreleased, not tested)

- D-2515: an installed app's job program takes `--one-job`: it runs the "process
  sign" job of the first organisation and undoes it. No app key, no claim.

## Unreleased (28 December 2026)

- D-2546: `installed.main` takes `SOURCE_APPLICATION` before the name written in
  the application, as the web start does.

- Removed: the task schedule record definition is gone (left over). The table, its rows and its upgrade steps stay.

## What makes these records (unreleased, not tested)

- Says by hand which function makes its records (`made_note=`).
  Declarations only: no right, road or write changes.

## Names at the front door (unreleased, not tested)

- `OUTCOME_OK`, `get_state` are given by `dotmac_durable_timers` itself.

## What a load plans for later is not a load's (unreleased, not tested)

- A timer due after it was recorded, and a task with a later `run_at`, carry no mark. A wait after a failure keeps it.

## A task a load queued is part of the load (unreleased, not tested)

- `task_runs.from_a_file` (step `dt_0011_task_from_a_file`): retries, later wake-ups and follow-up runs keep it; a load's work and other work never share a queued run (the load's `dedupe_key` is kept apart).

## Unreleased
- Settings page for when a background program counts as silent (rights held by nobody at the start).

## Health page (unreleased, not tested)

- Failed and stopped jobs are a section of the health page.

## 0.1.0a6 — unreleased (numbered in the tree for dependants)

- `runner_rights`: what the timers' tables give a limited runner login, fenced
  to the jobs and tasks its assembly composes. A runner whose assembly lists the
  rights of its login (provider `durable_timers.runner_rights`) is held to that
  list at start; `--check` makes the start checks and exits.

- `providers["durable_timers.legacy_tenant_settings"]`: row-security settings of
  the application that every transaction of a handler sets beside the kernel's.
- `providers["durable_timers.prepare_session"]`: called for every session a handler
  of an organisation is given.
- A short database fault while a run's session is opened is retried like one in
  the handler; before, the run ended failed at its first attempt.
- A task with `on_failed` queues that task in the save that ends a run without
  success (failed, cancelled, expired, refused) and is told whether an attempt
  had started. Migration
  `dt_0009_task_failed_signal`. The target must declare `retry_on=(Exception,)`
  and `cancel="owner"`.
- `context.progress(done, total)`: written by the runner at most every
  `progress_seconds`, for the current attempt only, and shown on the run pages.
  After a failed or slow write the runner waits before the next.
- A task with `cancel="owner"` has no generic cancel.
- A task whose ORM write meets a short database fault is tried again; before, it
  ended failed at its first attempt. A handler may catch a duplicate inside
  `begin_nested()`.
- A handler that closes its session ends failed; before, it counted as done with
  its work gone.
- A schedule change keeps a run that is already due, "run now" included.
- A schedule changed while a job is paused counts once it is resumed.
- Accepting and cancelling a generation take the stream's lock first, like
  scheduling: a "run now" pressed during a delivery could end in a deadlock.
- The regular round arms one job per transaction: arming several, it could
  deadlock with the history purge or with a runner that has another order of
  modules.
- A regular round with nothing to arm asks the same few queries whatever the
  number of jobs; before, four per job.
- A job that cannot be armed no longer keeps the jobs after it from being armed;
  the round still counts as failed.
- The purge of planned times goes on until it has caught up; before, it deleted
  at most 40,000 a day. Every purge stops after two minutes, keeps what it did
  and says that it is behind; before, the time limit undid all of its work.
- A job of whose history nothing is left goes on counting; before, it started
  again at 1 and repeated earlier idempotency keys.
- How long the purges keep what has ended, and how long they work, is the runner
  setting `retention`, with the values that were fixed before. The constants
  `HISTORY_RETENTION`, `PUBLISHED_OUTBOX_RETENTION` and `FINISHED_RUN_RETENTION`
  are gone.
- A purge deletes 10,000 rows at a time instead of 1,000. With a million rows
  in the outbox, 200,000 are gone in 22 seconds; before, 67,000 in 61.
- The job list declares its page name and shows the last result as a status.
- "Run now" pressed during the runner's regular round is no longer replaced by
  the usual time.
- The runner refuses to start for platform jobs when the platform tables are
  missing: an app chooses both planes before the first migration of this module.
- A cancel takes effect while a database block of the run is open, and two
  people pausing or running a job for the first time get no server error.
- Jobs without an organisation: declared `plane="platform"`, moved by the same
  moves as organisation jobs, in their own tables (migration
  `dt_0008_platform_runs`, platform role only). An app with such jobs gives the
  runner the platform dispatcher and platform database addresses.
- A run waiting to start whose wake-up was lost gets a new one in the runner's
  regular round; before, its job ran no more.
- A fault on the platform side (claim or drain) no longer stops the
  organisations' work; it is logged and the health probe's `lanes` warns.
- A job process holds only the login of the work it was started for: an
  organisation's never receives the platform login. This is not a wall between
  processes of one system user.
- Upgrading: stop an app's own outbox relay before migrating. Needs the
  prerequisite `outbox_kept_families.v1` on either plane.
- A relay claiming everything no longer takes wake-ups of either outbox. An app
  that supplies `claim_outbox_batch` itself has to leave out the prefixes listed
  in `claimed_event_prefixes`.
- Operator screens for them: compose `manifest.module_with_operator_pages` and
  name `durable_timers` in `platform_web_modules`.
- A running task with its own sessions is renewed while a database block of it
  is open: it is no longer taken for lost.
- A schedule with a cron text or number too long to store is refused with a
  message, and resuming a job waits for a schedule change made at the same time.
- Staff screens: schedules, jobs, waiting, failed and unknown outcome, with
  cancel, run again and checked. `/jobs/runs?view=unknown` is the address for
  runs a person must still check.
- The runner reads `providers["outbox.tenant_ids"]` in place of the `tenants`
  table, for an application that may not read it.
- A schedule change carries `seen`, the schedule last read: a change made
  meanwhile is refused with a message to reload, and the audit line is right.
- A time too far ahead ends the run `RetryAtTooFar` (limit now 30 days); "again
  now" waits at least `min_postpone_seconds` (30).
- A job's schedule can be changed in the app, within the range it declares,
  with its own right and audit. Migration `dt_0007_job_schedule`.
- `RetryAt`: a handler asks to be run at a stated time. Migration
  `dt_0006_task_retry_at`.
- `own_session` tasks: short transactions, no connection held while talking,
  and `OutcomeUnknown` for a handler that cannot tell what happened.
- A refused task run no longer holds up its key; it ends `refused` and can be
  repeated. `TaskSpec.strict_key_order` keeps queue order instead.
- With several organisations the longest-due run of a lane goes first.
- A child process is replaced after any run that did not succeed.
- `execution`: the moves of a task run (start, finish, fail, lose, renew,
  recover, wake the next of a concurrency key), each guarded by the run token.
  `RunPolicy` holds their settings.
- A run with an unknown outcome is kept until `mark_outcome_checked` records who
  checked it, and the usual 14 days after.
- A job run that failed for good is ended first and recorded after, so a record
  that cannot be written never runs the handler again.
- A run waiting for a busy key asks again less often the further back it is
  (`busy_retry_max_seconds`). Expired runs of unknown tasks no longer stand in
  front of known ones. A handler that swallows a database fault no longer hides
  it from the retry rule.
- A watchdog ends a child on time while the database does not answer. Recovery
  settles one run per transaction. Waiting runs that could not start are parked
  out of the claim's way, and organisations take turns. Memory is read per run,
  idle children never block new work, and each lane has a 512 MiB default.
- Kernel floor `>=0.1.0a113`: the dataset declaration needs it.
- A running job is the audit actor (`job_actor`); the kernel floor rises with it.
- `enqueue_task`, which `dotmac-reporting` imports.
- Declares the `durable_timers.runs` dataset.
- The runner installs what modules contribute; without this the recycle bin's
  daily removal failed in it.
- `JobOutcome` now comes from `dotmac_kernel.jobs`; raise the kernel floor to the
  release that has it.
- The job's `max_attempts` is checked under the timer identity lock, after the
  generation is accepted: a run that committed, or is still committing, is no
  longer dead-lettered by a reclaimed event.
- FastAPI 0.118 to 0.120 are refused, matching the Kernel's range.

## UNRELEASED - 0.1.0a5 (wider FastAPI range)

Source preparation only; not built or published. 0.1.0a4 is published and
immutable.

- The supported FastAPI range is widened from `>=0.111,<0.116` to
  `>=0.111,<0.141`, matching the Kernel's range. No migration, schema,
  behaviour or Kernel-floor change. On FastAPI 0.118 and later, dependencies
  with `yield` finish after the response is sent.

## 0.1.0a4 (function search_path hardening)

Published (tag `dotmac-durable-timers-v0.1.0a4`).

- Migration `dt_0004_definer_pg_temp`: hardens the `search_path` of the six
  `mod_timers` functions that run with their owner's rights, setting it to
  `pg_catalog, pg_temp` (system catalogue first, temporary schema last).
  Only that setting changes: owner, privileges, signatures and bodies are
  untouched, and no table or row is locked or written. The revision checks the
  catalog before and after and refuses to finish if any such function is left
  unpinned or if owner, privileges or bodies moved. It works from the catalog,
  so it is correct for any plane selection, and it needs no new Kernel revision:
  the Kernel floor stays `>=0.1.0a111`.
- Run the migration as `app_admin`, a role that inherits it, or a superuser;
  any other role fails with a PostgreSQL ownership error.
- Downgrade restores the previous, weaker setting; production is build-forward.
- Existing adopters moving to a4 must run the new revision; the `durable_timers`
  migration head becomes `dt_0004_definer_pg_temp`.

## 0.1.0a3 (job runner)

Published (tag `dotmac-durable-timers-v0.1.0a3`). 0.1.0a2 is published and
immutable, so the runner could not be folded into it.

- Job runner (Starter parity programme, Wave 0 lane B). Reads the assembly's
  `ModuleRegistry.jobs()` (`JobSpec`, kernel contract 2), keeps one live timer
  generation per (tenant, module, job), and runs each due generation through
  `JobDispatchTransport` for the new `durable_timers.job_due.v1` event: at most
  once per generation (`accept_trigger`), in the event tenant's RLS session,
  scheduling the next generation in the same transaction. Retry, backoff and
  dead-lettering use the kernel relay; a dead letter writes a tenant audit row
  and a health observation through an assembly-bound `JobHealthSink` port.
- Second process from the same image: `python -m dotmac_durable_timers.run
  --assembly module:attr`, two DSNs (`outbox_dispatcher` and `app_user`), clean
  SIGTERM. Tenant plane only; platform-plane jobs are refused at boot.
- Built-in jobs: `timer_history_purge`, `published_outbox_purge`.
- Contract-2 staff surface (API and page): job list, next due, last outcome,
  dead letters, and audited run-now / pause / resume under
  `durable_timers.jobs.read|run|manage`.
- Migration `dt_0002_job_states` (tenant plane): `mod_timers.job_states` with
  FORCE RLS; requires `tenant_audit_log.v1`.
- R2 review follow-ups: the runner claims through the kernel's type-scoped claim
  (`run_once_by_type(event_types=("durable_timers.job_due.v1",))`, prerequisite `outbox_typed_claim.v1` verified by `dt_0003`), so foreign outbox
  events are never claimed; a failing
  health sink is logged, never raised; an event already dead-lettered is never
  re-run; a purged outbox row re-arms the job; boot reads back both roles and
  refuses a shared, superuser or BYPASSRLS tenant role; suspended or deleted
  tenants run and arm nothing; one event is claimed at a time so SIGTERM stops
  after the event in hand; wildcard-hour cron runs in both passes of the autumn
  repeated hour.
- Deploy surfaces (projects-ff D8 review): each DSN is read from a 0400 root-or-self-owned regular file (`--dispatcher-dsn-file`, `--database-dsn-file`, or `*_FILE` variables; no plain-value form); a heartbeat file plus `python -m dotmac_durable_timers.probe ping|tick` serve the deploy health probe; `--batch-size` accepts only 1.
- R2 r2 fixes: `published_outbox_purge` deletes only this module's own
  `job_due` rows (it previously deleted every module's `sent` outbox rows);
  the heartbeat carries `drain_ok_at` (a drain that returned without raising)
  and `tick_at` is stamped only by a reconcile pass with no tenant failure,
  and `probe tick` requires both to be fresh; the boot role check is positive
  (the dispatcher can EXECUTE the typed claim and reads no tenant, job-state or
  outbox table; the tenant role is not a member of `outbox_dispatcher` or
  `app_admin`, owns no relation, and both DSNs name one database); an event
  whose final attempt already failed is never run again when only the
  dead-letter hook failed (`exhausted_event_id` on `job_states`, in the
  unreleased `dt_0002`); the heartbeat temp file is created `O_EXCL` 0600 with
  a random name; a non-UTF-8 DSN file or a malformed DSN exits 2 naming only the
  type. `durable_timers.jobs.run` and `.manage` now say plainly that they
  control EVERY module's scheduled jobs in the tenant.
- Adoption gate: a consumer must set an explicit `surface_selection` before
  adopting a3 (the staff routes and page are new). Release gate: the kernel floor
  rises to `>=0.1.0a111`, the kernel that first ships `dotmac_kernel.jobs`
  (done; proven by `module_floor_check`).
- The manifest is now contract 2 and declares `fastapi` as a dependency; the
  kernel floor is `>=0.1.0a111`, the release that publishes `dotmac_kernel.jobs`.

## UNRELEASED - 0.1.0a2 proposal

Proposed successor for a fresh build through the modern release provenance
lane, for the cutover-release-1 aggregate. This version has not been built or
published.

- Runtime behavior, public API and migrations remain unchanged from the
  published a1 source; the Kernel floor remains `>=0.1.0a72` for that
  candidate only (the a3 candidate above raises it to `>=0.1.0a111`).
- Declare a new `0.1.0a2` candidate identity rather than reissue a1 or relabel
  its tag. The three version surfaces, the catalogue row and the
  declared-publication baseline change; the a1 tag and its historical evidence
  remain unchanged.
- `EXTRACTION.toml`: the adoption plan (`shadow_and_drift`, `first_cutover`,
  `next_action`) is rewritten from a shadow comparison to saved tests plus a
  backtest. No shadow run or N-day gate is part of adoption.
- The ten PostgreSQL proofs and their sensitivity companions are to be re-run
  on the CI integration job for the exact candidate head; see the PR for the
  recorded result.
- A fresh build, publication, install-back verification, canonical tag
  evidence and an accepted release record remain required before a2 can be
  adopted. This proposal does not establish a product authority switch.

## 0.1.0a1

- Initial publication (tag `dotmac-durable-timers-v0.1.0a1`): generation-safe
  durable timers on selectable tenant and platform planes over the kernel
  outbox relay.
