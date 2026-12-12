# Billing opening import: memory gate

`dotmac-billing` 0.1.0a16 needed several GB in a single Postgres backend for one
opening receipt INSERT at production manifest size (~23.5 MB). Cause: the
receipt and window guards cast the same `json` evidence to `jsonb` once per check
(64 casts in `admit_opening_receipt`) and PL/pgSQL keeps each parse alive until
the statement ends. Every window touch also rewrote the whole evidence.

Fixed by migration `bi_0023_opening_parse_once`:

- S1: each affected guard parses `<record>.evidence` once into a local variable
  and every check reads the variable. No check is added, removed or weakened.
- S1 also covers the seal and hold-admission path: `guard_opening_hold_admission`
  parses the window evidence once and `opening_closure_defects` parses each
  receipt's evidence once per row instead of four times.
- Apply time: decoded evidence is reused within one apply call instead of
  re-decoded (type hints and type shapes are cached per class; each decoded value
  validates its own subtree once; a window or receipt is decoded once per content
  digest and the receipt just written is seeded; equal manifests share one
  fingerprint). The `check_opening_account` and `check_opening_posting` deferred
  row triggers, which fired the full check once per row at COMMIT, now only enqueue
  `(transaction, kind, group)` into a private table (`opening_check_queue`: no
  application role has any privilege on it). The enqueue and run functions are
  SECURITY DEFINER with `search_path = pg_catalog, pg_temp` (`pg_temp` last, so a
  caller cannot shadow `uuid` with a temporary domain) and EXECUTE on them is revoked
  from PUBLIC (so nobody else can attach them to a table). One deferred constraint
  trigger on the queue runs the unchanged full check once per group. No GUC, counter
  or other caller-writable state decides whether a check runs. Every validation still runs on every distinct input.
- S2: the window UPDATE guard compares columns (evidence by exact text) instead
  of `to_jsonb(NEW)` / `to_jsonb(OLD)`, so a touch no longer rewrites the evidence.
- Not changed: receipts still embed the full manifest.

## The gate

`tests/test_billing_opening_import_memory.py` builds a synthetic window manifest
of 2,565 partitions (at least 4,279 items and 23.5 MB stored), provisions the
window, imports two real partitions, seals the window (every other partition
held) and admits one held partition after the seal, all against a Postgres
container capped at 2 GiB with no swap. It asserts:

- the server was not restarted, Docker did not OOM-kill it, and the cgroup's
  `memory.events` `max` counter is 0 (the limit was never even reached);
- sampled anonymous (non-cache) memory stays under 75% of the cap. `memory.peak`
  is reported but not used as a bound: it includes reclaimable page cache and can
  never exceed the cap;
- the window's TOAST relation grew by less than 1 MB during the apply;
- per receipt: client CPU, database time (wall minus client CPU) and wall time stay
  under `BILLING_OPENING_RECEIPT_CPU_SECONDS`, `BILLING_OPENING_RECEIPT_DB_SECONDS`
  and `BILLING_OPENING_RECEIPT_SECONDS`, and the wall-time projection over 2,565
  partitions stays under `BILLING_OPENING_PROJECTED_HOURS` (the overnight window, 10 h);
- the test process's peak RSS is recorded (and bounded), because the decode and
  validation caches are scoped to one apply call and must not pin a manifest
  between runs.

A second test inserts 2,565 receipt rows directly (guards and foreign keys off for
that insert only, in a scratch database) and runs both `opening_closure_defects`
overloads over all of them under the same cap: memory must stay flat in the row
count, and the function must really evaluate every row (a one-unit control change
must produce exactly one defect).

It runs only when `BILLING_OPENING_MEMORY_CONTAINER` names that container, which
the `billing-opening-memory` CI job does. The ordinary integration job skips it
(its Postgres is uncapped). The measured numbers are printed as
`OPENING_MEMORY_REPORT {...}` and uploaded as `billing-opening-memory-report.json`.

Not covered: the seal and closure rows carry padded (256 KB) evidence, not 23 MB
manifests; storing 2,565 full manifests (about 59 GB) is not possible in CI.

Local equivalent:

    docker run -d --name pg-mem --memory=2g --memory-swap=2g \
      -e POSTGRES_PASSWORD=postgres -e POSTGRES_HOST_AUTH_METHOD=trust \
      -e POSTGRES_DB=starter_test -p 127.0.0.1:5434:5432 postgres:16
    # migrate with `alembic upgrade heads`, then
    BILLING_OPENING_MEMORY_CONTAINER=pg-mem TEST_DATABASE_URL=... \
      TEST_MIGRATION_DATABASE_URL=... pytest tests/test_billing_opening_import_memory.py -s

Refusal canaries (`tests/test_billing_opening_guard_refusals_pg.py`) run in the
ordinary integration job and pass on both bi_0022 and bi_0023.

## The ERP CLI must wrap the partition loop in `opening_apply_scope()`

The gate projects the apply from a steady-state receipt measured inside
`dotmac_billing.opening_queries.opening_apply_scope()`: the window manifest decodes
once for the run instead of once per partition. A single `import_opening_account_v2`
call opens its own scope when none is active, so nothing breaks without it, but each
receipt then pays the cold cost (about 15 s instead of 11 s on the hosted runner,
which is about 11 h instead of 8 h over 2,565 partitions). The ERP repin must wrap the
whole partition loop in `opening_apply_scope()` and the F6.5 packet must read that
back. That change belongs to the ERP side and is not part of this repository.

## Reading the projection

The reported projection is 2,565 x the steady-state receipt time plus the seal time
measured by the gate (two receipts). Held-partition admissions are not in it: each
takes `hold_admission_seconds` and their number comes from the F6 plan. The seal at
the full receipt count is bounded for memory by the closure test (2,565 inserted
rows) but its time at 23 MB evidence per row is estimated, not measured in CI.

