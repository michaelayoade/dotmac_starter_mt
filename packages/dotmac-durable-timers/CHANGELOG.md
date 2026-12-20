# Changelog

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
