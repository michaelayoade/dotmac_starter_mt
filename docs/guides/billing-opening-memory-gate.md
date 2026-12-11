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
- Apply time (service, no schema change): decoded evidence is reused instead of
  re-decoded (type hints and type shapes are cached per class; each decoded value
  validates its own subtree once; a window or receipt is decoded once per content
  digest). Every validation still runs on every distinct input.
- S2: the window UPDATE guard compares columns (evidence by exact text) instead
  of `to_jsonb(NEW)` / `to_jsonb(OLD)`, so a touch no longer rewrites the evidence.
- Not changed: receipts still embed the full manifest.

## The gate

`tests/test_billing_opening_import_memory.py` builds a synthetic window manifest
of 2,565 partitions (at least 4,279 items and 23.5 MB stored), provisions the
window, imports two real partitions, seals the window (every other partition
held) and admits one held partition after the seal, all against a Postgres
container capped at 2 GiB with no swap. It asserts:

- the server was not restarted and Docker did not OOM-kill it;
- the container's cgroup peak stays under 90% of the cap;
- the window's TOAST relation grew by less than 1 MB during the apply;
- one receipt (import + commit) stays under `BILLING_OPENING_RECEIPT_SECONDS`
  and the apply time projected over 2,565 partitions stays under
  `BILLING_OPENING_PROJECTED_HOURS`.

It runs only when `BILLING_OPENING_MEMORY_CONTAINER` names that container, which
the `billing-opening-memory` CI job does. The ordinary integration job skips it
(its Postgres is uncapped). The measured numbers are printed as
`OPENING_MEMORY_REPORT {...}` and uploaded as `billing-opening-memory-report.json`.

Not covered: only two receipts exist when the seal runs, so the seal's per-receipt
evidence parse (one per receipt since bi_0023) is measured for two rows, not 2,565.

Local equivalent:

    docker run -d --name pg-mem --memory=2g --memory-swap=2g \
      -e POSTGRES_PASSWORD=postgres -e POSTGRES_HOST_AUTH_METHOD=trust \
      -e POSTGRES_DB=starter_test -p 127.0.0.1:5434:5432 postgres:16
    # migrate with `alembic upgrade heads`, then
    BILLING_OPENING_MEMORY_CONTAINER=pg-mem TEST_DATABASE_URL=... \
      TEST_MIGRATION_DATABASE_URL=... pytest tests/test_billing_opening_import_memory.py -s

Refusal canaries (`tests/test_billing_opening_guard_refusals_pg.py`) run in the
ordinary integration job and pass on both bi_0022 and bi_0023.
