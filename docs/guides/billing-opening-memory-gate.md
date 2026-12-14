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
  from PUBLIC (so nobody else can attach them to a table). The INVOKER function they
  all call, `opening_[platform_]invoice_room_at`, is pinned the same way (ALTER
  FUNCTION, body untouched, EXECUTE kept): it declares `record` variables, and `record`,
  unlike `numeric` or `bigint`, is not a grammar keyword, so a temporary `record`
  domain could otherwise run the caller's code as the owner. A catalog test requires
  every function reachable from a definer to be pinned or to declare only keyword types. One deferred constraint
  trigger on the queue runs the unchanged full check once per group. No GUC, counter
  or other caller-writable state decides whether a check runs. Every validation still runs on every distinct input.
- S2: the window UPDATE guard compares columns (evidence by exact text) instead
  of `to_jsonb(NEW)` / `to_jsonb(OLD)`, so a touch no longer rewrites the evidence.
- Not changed: receipts still embed the full manifest.

## The gate

`tests/test_billing_opening_import_memory.py` builds a synthetic window manifest
of 2,565 partitions (at least 4,279 items and 23.5 MB stored), provisions the
window, imports four real partitions (the first is cold, three are steady state),
seals the window (every other partition held) and admits two held partitions after
the seal, all against a Postgres container capped at 2 GiB with no swap. It asserts:

- the server was not restarted, Docker did not OOM-kill it, and the cgroup's
  `memory.events` `max` counter is 0 (the limit was never even reached);
- sampled anonymous (non-cache) memory stays under 75% of the cap. `memory.peak`
  is reported but not used as a bound: it includes reclaimable page cache and can
  never exceed the cap;
- the window's TOAST relation grew by less than 1 MB during the apply;
- CPU cost per steady receipt, each the MINIMUM over the three steady receipts: the
  client's process CPU (`time.process_time`) and the Postgres backend's own CPU
  (utime + stime of its PID from `/proc/<pid>/stat`, read with `docker exec`), both at
  most 1.3x the baselines recorded below. Wall time, database time and the projection
  are REPORTED, never asserted in CI: the hosted runner is a shared 2-vCPU machine
  whose wall time varied 1.5x between identical runs (projections 7.4, 8.0, 9.4,
  10.3 and 11.6 h);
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

Local equivalent (the timing judgement lives here, see the next section):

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

## Timing: everything inside 10 h, judged locally in Docker

Michael's ruling: the opening apply must fit an overnight window of 10 h, counting
EVERYTHING inside it: every receipt, the seal and every held-partition admission.
CI guards the CPU cost per receipt (above). The wall-time judgement is the local
Docker run of the same test, on a machine without noisy neighbours, with the same
2 GiB cap:

    docker run -d --name pg-mem --memory=2g --memory-swap=2g \
      -e POSTGRES_PASSWORD=postgres -e POSTGRES_HOST_AUTH_METHOD=trust \
      -e POSTGRES_DB=starter_test -p 127.0.0.1:5434:5432 postgres:16
    # migrate: MIGRATION_DATABASE_URL=postgresql+psycopg://postgres:postgres@127.0.0.1:5434/starter_test \
    #          alembic upgrade heads
    BILLING_OPENING_MEMORY_CONTAINER=pg-mem BILLING_OPENING_HELD_PARTITIONS=<H> \
      BILLING_OPENING_CLIENT_RSS_BYTES=3000000000 \
      TEST_DATABASE_URL=... TEST_MIGRATION_DATABASE_URL=... \
      pytest tests/test_billing_opening_import_memory.py -s

(`BILLING_OPENING_CLIENT_RSS_BYTES` is only raised because macOS counts RSS
differently from the hosted Linux runner.) It prints one line:

    OPENING_TIMING_PROJECTION 2565 x <steady receipt> s + <seal> s + H x <held admission> s = <hours> h (window 10 h; break-even held partitions N)

`H` is `BILLING_OPENING_HELD_PARTITIONS`, the number of held partitions in the F6
plan; while that is unknown it is 0 and the line reports the break-even `N`, the
number of held admissions that still fits. The seal term is the larger of the seal
measured with four receipts and the full-size estimate of 780 s (13 minutes, about
0.32 s per receipt row at 40 MB of evidence), so the projection and the break-even
include the seal automatically. The F6.5 packet must read back the actual seal time,
and time the first N partitions on the real host under `opening_apply_scope()`.

### Recorded measurements

Local = this Mac, Docker Desktop, **native arm64** (`docker image inspect postgres:16`
reports `arm64`, the container's `uname -m` is `aarch64`: no Rosetta/amd64 emulation),
Postgres 16 capped at 2 GiB, run of 2026-12-12.

| Measure (steady = minimum over the 3 steady receipts) | Hosted CI (two runs) | Local Mac Docker, arm64 |
|---|---|---|
| steady receipt, wall | 10.7 s and 11.5 s (up to 16.6 s on a slow runner) | **8.3 s** |
| client CPU / Postgres backend CPU per steady receipt | 5.3-5.4 s / 5.2-6.0 s (7.6 s / 8.8 s on a slow runner) | 4.0 s / 3.3 s |
| seal (4 receipts) | 5.2-5.4 s | 3.5 s |
| held admission | 21.4-23.2 s | 16.9 s |
| projection, H = 0 | 7.6-8.2 h (11.8 h on a slow runner) | **5.90 h** |
| break-even held partitions inside 10 h | 277-403 | **871** |

CI CPU ceilings are expressed relative to a calibration run in the same job (client:
a stdlib-only dataclass/json/hashlib workload with no dotmac code, so a regression in
the code under test cannot move it; backend: hashing and jsonb parsing in SQL), because identical code cost 5.4 s and 7.6 s of client CPU on two hosted runs.
The baseline ratios are recorded in the test: client 5.9 (hosted measurements 5.86 and
5.25 with the stdlib-only calibration) and backend 1.8 (hosted 1.74-1.81, one run
2.17); local arm64 gives about 7.2 and 1.1, because the calibration is a different
mix of work, so the ceilings apply to hosted CI only. The ceiling is 1.3x.

### Cost of the `search_path` pin on `opening_[platform_]invoice_room_at`

A function-level `SET` has a cost (about +63% on a sequential scan and +20% on an
insert for an RLS-using function on PG16), so it was measured where this one runs:
- per call, 20,000 calls of `opening_invoice_room_at` against an imported invoice:
  39.0 us pinned, 39.3 us unpinned (no difference);
- per receipt (local arm64, 2 GiB, same test, paired runs): unpinned steady receipt
  8.3 s wall / 3.3 s backend CPU / 4.1 s client CPU; pinned 8.2 s / 3.3 s / 4.0 s and
  8.9 s / 3.5 s / 4.2 s, so between 0 and +7%, the run-to-run noise.
`room_at` is called a handful of times per receipt (once per invoice, from the run
trigger), not per row, so the clause is far below the 10% threshold and no rewrite
(typed row variables / keyword-type scalars) was needed. Quoting matters: the pin is
written as the unquoted list `SET search_path = pg_catalog, pg_temp`; the quoted
literal `'pg_catalog, pg_temp'` stores one bogus schema name, `pg_temp` is then
searched first and the function is capturable. The catalog test parses
`proconfig` and requires exactly the two schemas in that order, and a negative unit
case proves the quoted form fails it.

