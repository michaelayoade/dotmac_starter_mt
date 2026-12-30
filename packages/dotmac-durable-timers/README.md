# dotmac-durable-timers

`dotmac-durable-timers` owns durable timer identity, generation,
supersession, generation-aware cancellation, trigger acceptance/rejection
evidence, opaque source-version carry and terminal-history retention.
It is a selectable dual-plane module: each adopting application installs the
tenant plane, the platform plane, or both into its own database.

For timers, the module does not scan for due work or own a dispatcher. A
schedule writes an ordinary kernel outbox event in the caller's transaction
and sets its `available_at` to the requested due instant. The kernel relay owns
claiming, leasing, retry and dead-letter behavior.

The consuming module owns and declares each output event type on its manifest;
scheduling refuses an undeclared code before it touches the database. The
package exports typed lifecycle/read ports and does not export its ORM models.

All business instants are explicit inputs. The module reads no wall clock and
never commits or rolls back the caller's transaction.

## Where due work is claimed

Due work is claimed in one place. Wake-up events are claimed only through the
kernel's type-scoped outbox claim. Task runs are locked and skipped only in
`execution.py`, and there only by `start_run`, `renew_runs` and
`recover_expired`. No other file may lock and skip rows, and no file claims the
outbox itself, builds its own session factory or commits outside the relay
transport. `tests/architecture/test_durable_timers_module.py` enforces this.

## What a stop, a lost run and a repeat mean

Every task declares `safe_to_repeat`; there is no default. A stop asked while a
handler runs is too late once it has returned: the run ends `succeeded` and
keeps `cancel_requested_at`. A task that is not safe to repeat and is stopped on
request or lost ends `failed` with `OutcomeUnknown`, never `cancelled`; one that
fails by its time limit or an error keeps that error. Either way its view's
`note` says the effect may already have happened.
`list_unknown_outcomes` returns those runs for the screen that shows them to
staff (the app health details page; this module builds none). Such a run is
never purged by age: it stays until `mark_outcome_checked` records who checked
it, and as long as other runs after that. A job run that failed for good is ended
first (`settling`) and then recorded (job state and audit row); a record that
cannot be written is tried again and never runs the handler. A request that joins a queued
run keeps the later expiry, and a request without one removes it. A request
naming another lane adds a wake-up there; the runner moves the run only to a
higher lane. A run whose wake-up is lost holds no other run back. The wait for
a runner that accepts a run counts from the first refusal (24 hours for a job). Every move
refuses a session bound to another organisation, or to none.

## Tasks that talk to something outside

A task declared with `mode="own_session"` (SSH to a device, a call to a
provider, reading a large file) is not given a session. Its handler takes
`(sessions, args, context)` and reads and writes in short blocks:

    with sessions.transaction() as db:
        address = ...read...
    reply = talk(address)  # no connection is held here
    with sessions.transaction() as db:
        ...write...

Each block commits when it ends, only while the run is still held, and releases
its connection; the database ends a block left idle
(`idle_transaction_seconds`, 30). What a block committed stays if the run fails
later. A task that is not safe to repeat and is lost ends `failed` with
`OutcomeUnknown`. A handler that sent something and got no certain answer raises
`OutcomeUnknown`: no retry, and a person checks it.

## Asked to come back later

A provider that says "try again after" has done nothing: the handler raises
`RetryAt(instant)` or `RetryAt(timedelta(...))`. The run waits until then
without using an attempt, so this also holds for a task that is not safe to
repeat. Only raise it when nothing was done. At most `max_postponements` (20)
times and `max_postpone_seconds` (30 days) ahead, else the run fails (`RetryAtTooFar`
beyond that). It waits at least `min_postpone_seconds` (30), even when asked
for at once; a time at
or past `expires_at` expires it.

## Changing a schedule in the app

A job's schedule in code is its default. With
`durable_timers.jobs.schedule` an administrator puts an interval or a cron
expression over it (`PUT .../jobs/{module}/{job}/schedule`), or goes back
(`DELETE`); both are audited with the schedule before and after. The job
declares the range (`min_interval_seconds`, 60; `max_interval_seconds`, 31
days); a job that is not pausable keeps its schedule. A stored change the code
no longer allows is ignored.

## When a run ends without success

`TaskSpec.on_failed` names another task of the same module. When a run ends
`failed`, `cancelled`, `expired` or `refused`, a run of that task is queued in the
same save with `RunFailed` (run id, arguments, status, error class, `started`).
The target is the one stored when the run was queued. `started` says that an
attempt had begun, so that something may have been done, also by a run that was
refused at a retry. Raise for a status you do not know: the signal then shows as
failed instead of passing unseen. A refused run that is repeated is a new run,
with a signal of its own if it fails. The target declares `args_model=RunFailed`,
`safe_to_repeat=True`, `retry_on=(Exception,)` and `cancel="owner"`, and has no
`on_failed` of its own. It can run twice, so it checks what it is told about. If
its last attempt fails too, nothing follows: it is shown as failed until ended
runs are purged.

`cancel="owner"` refuses the generic cancel. The declaration decides, so a
process where the module is not installed does not know it and can cancel such a
run, a queued signal included. That is the way to clear what a removed module
left behind; do not cancel runs of a module from an app that does not have it.

`context.progress(done, total)` is for display: the runner writes it now and
then, and a value that cannot be written is dropped.

## A run that cannot start, and order

A run this runner does not accept (unknown task, rejected arguments) lets the
others of its key pass and, after `refused_after_seconds` (900), ends
`refused` with the reason. This attempt did nothing, an earlier one may have;
`repeat_run` queues it again. A
task whose order per key must be kept declares `strict_key_order`: later runs of
the key then wait behind a retry, and behind a refused run, which stays, with a
note, until it is accepted or cancelled.

## Writing a handler

Keep no state in module globals or `os.environ`, and leave no thread running:
a process serves many runs, of different organisations (a new one after
`child_runs`, 100, and after any run that did not succeed).

## Steps

Work in several parts is one task per part: each handler calls `enqueue_task`
for the next in its own transaction (with its last commit, for `own_session`).
The next part exists only if this one succeeded, and a failed part is retried
or reported on its own. There is no separate "steps" mode, and no groups.

## Which organisations are served

By default the `tenants` table says. An application whose `app_user` may not
read it sets the supplier below, and the runner never reads the table. An
organisation left out is not served; with several, their runs take turns.

The supplier is a stable contract, shared with Starter's relay:

```python
# dotmac_durable_timers.organisations
TENANT_IDS_PROVIDER_KEY = "outbox.tenant_ids"
TenantIds = Callable[[], Iterable[UUID]]

assembly.providers["outbox.tenant_ids"]: TenantIds  # optional
```

It takes no argument and returns the ids to work for (one, for a single
organisation). It is called often, so keep it cheap. An error it raises, or a
value that is not a `UUID`, stops that pass; nothing is run for a guessed
organisation.

An application whose row security reads a setting of its own beside the kernel's
`app.current_tenant` names it, as for its own `DatabaseRuntime`. Every
transaction a handler runs in then sets it, for every task and job; without it
the application's tables look empty to a handler, with no error.

```python
assembly.providers["durable_timers.legacy_tenant_settings"] = ("app.other_name",)
```

One that also keeps something on the session (a filter of its own ORM) gives a
function. It is called for every session a handler of an organisation is given,
in both modes, so no handler has to think of it. If it fails, the run fails; if it
leaves the session with another organisation, the run fails too.

```python
assembly.providers["durable_timers.prepare_session"] = prepare  # (session, tenant_id)
```

## Limits of the runner

- Each lane stops a child above `child_memory_bytes` (512 MiB unless set;
  `None` removes the limit). A watchdog that needs no database ends a child on
  time even while the database does not answer.
- A helper started in a session of its own survives the kill. Start helpers
  with `dotmac_kernel.child_process.ChildProcess`.
- A supervisor that is stopped but not dead leaves its children running. The
  lease protects database work, not effects outside it.
- If the database loses a commit it had confirmed (asynchronous commit, or a
  failover to a copy that lags), a task that is not safe to repeat can start
  twice.
- A run parked behind a busy key or a suspended organisation is at most
  `busy_retry_max_seconds` (or the suspended wait) late if a wake-up is missed.

## Job runner (0.1.0a3)

Modules declare recurring work as `JobSpec`s on `ModuleManifest.jobs`. This
module runs them: `python -m dotmac_durable_timers.run --assembly module:attr`
is a second process from the same image. It uses two credentials, the
`outbox_dispatcher` role for claim and settle only and `app_user` for every
tenant read and every handler (inside the event tenant's RLS session). A job
is a timer stream; its generation is the idempotency key. A handler is
`handler(session, scope, run_context) -> JobOutcome` and must be idempotent.
Failures retry with the job's backoff, then dead-letter through the relay with
an audit row and a health observation (the assembly binds a `JobHealthSink`
under `providers["durable_timers.health_sink"]`). There is no staff queue.

Operational notes: the runner claims through the kernel's type-scoped claim for
`durable_timers.job_due.v1` only, so another module's outbox events are never
leased and stay for their own relay (and this runner never claims a foreign
type); it claims one event at a time so SIGTERM stops after the event in hand; at boot it reads back
both database roles and refuses a shared role, a superuser or BYPASSRLS tenant
role, or a dispatcher that can read tenant data. A handler must not commit or
roll back the session it is given. A consumer adopting 0.1.0a3 must declare an
explicit `surface_selection` so the new staff surface is not mounted by default.

**Permissions are global across modules.** `durable_timers.jobs.run` and
`durable_timers.jobs.manage` let staff run-now, pause and resume EVERY
module's scheduled jobs in the tenant, including jobs other modules declare
later; they are not scoped to this module's own jobs. The built-in
`published_outbox_purge` deletes only this module's own `job_due` outbox rows.

How long they keep what has ended is the runner setting `retention`:
`sent_events_seconds` (7 days), `ended_runs_seconds` (14 days),
`timer_history_seconds` (14 days) and `purge_seconds` (120), after which a purge
stops, or at half its run's time limit when that is sooner.
