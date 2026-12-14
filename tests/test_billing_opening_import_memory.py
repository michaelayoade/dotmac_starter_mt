"""Opening import at production manifest scale under a 2 GiB Postgres (bi_0023).

Billing 0.1.0a16 stored the whole window manifest in every receipt and the
guards re-parsed it once per check, so one receipt INSERT needed several GB in a
single backend. This proves the fixed guards at production scale, against a
Postgres whose container is capped at 2 GiB: a synthetic window manifest of at
least 2,565 partitions, 4,279 items and 23.5 MB stored (the F6.5 shape; the
fixture partitions are larger than the real ones, so the manifest is bigger),
real receipts for two admitted partitions, the seal of the window (every other
partition held) and the post-seal admission of one held partition. It also
bounds the time of one receipt import, and the apply time projected over all
2,565 partitions.

The cap is a property of the database server, not of the test, so the scale
proof only runs when ``BILLING_OPENING_MEMORY_CONTAINER`` names the capped
Postgres container (the dedicated ``billing-opening-memory`` CI job sets it;
see docs/guides/billing-opening-memory-gate.md). In the ordinary integration
job it is skipped, and the refusal canaries in
``test_billing_opening_guard_refusals_pg.py`` keep running there.

Everything is invented: identities are random UUIDs and amounts are fixture
amounts. Nothing derives from customer data.
"""

from __future__ import annotations

# SQL identifiers are closed Billing plane/table names.
# ruff: noqa: S608, S603, S607, E501
import hashlib
import json
import os
import resource
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, replace
from unittest import mock
from uuid import uuid4

import pytest
from dotmac_billing.opening_contracts import OpeningPopulationCountsV1
from dotmac_billing.opening_queries import opening_apply_scope
from dotmac_billing.opening_receivable_queries import get_opening_import_receipt_v2
from dotmac_kernel.planes import ModulePlane
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from tests import test_billing_isolation as b
from tests import test_billing_non_cash_credit as noncash
from tests import test_billing_opening_cash_import as cash
from tests import test_billing_opening_hold_admission as holdt
from tests import test_billing_opening_receivable_import as ar

CONTAINER = os.environ.get("BILLING_OPENING_MEMORY_CONTAINER")
CAP_BYTES = 2 * 1024**3
# F6.5 production shape (RCA-F6.5-OOM-20261211): 2,565 partitions, 4,279 items,
# a 23.5 MB stored window manifest. The fixture's partitions are bigger than the
# real ones, so meeting the partition and item counts also exceeds the bytes.
PARTITIONS = 2565
MIN_ITEMS = 4279
EXTRA = 400  # invented partitions that keep a second invoice (sets the byte size)
MIN_STORED_BYTES = 23_500_000
# Timing is judged where it applies (Michael, 2026-12-12): the whole opening apply,
# receipts + seal + held-partition admissions, must fit 10 h. Hosted CI is a shared
# 2-vCPU runner whose wall time varies by about 1.5x between identical runs (7.4,
# 8.0, 9.4, 10.3 and 11.6 h projected), so CI asserts CPU COST only: the client's
# process CPU and the Postgres backend's own CPU (utime+stime of its PID from
# /proc/<pid>/stat), each the MINIMUM over the steady-state receipts. Wall time and
# the projection are reported, never asserted here; the local Docker run (see the
# guide) prints the one projection and the break-even number of held partitions.
# Baselines are the hosted minima recorded in the guide; ceilings are 1.3x.
STEADY_RECEIPTS = 3  # after the first (cold) receipt, which decodes the window
ADMITTED = 1 + STEADY_RECEIPTS
HELD_REAL = 2
WINDOW_HOURS = 10.0
# CPU time is not a constant either: identical code measured 5.4 s and 7.6 s of client
# CPU (and 6.0 s and 8.8 s of backend CPU) on two hosted runs, because the runner's
# CPU model and load differ. So each cost is divided by a fixed CPU workload run in the
# same job (client: stdlib-only dataclass, json and hashlib work with no dotmac_*
# code; backend: parsing and hashing in SQL), and the ceiling is 1.3x the recorded ratio. Baselines are ratios.
CLIENT_COST_BASELINE: float | None = 5.9  # stdlib-only calibration; hosted 5.86, 5.25
BACKEND_COST_BASELINE: float | None = (
    1.8  # steady backend CPU / calibration (hosted 1.74-1.81; one run 2.17)
)
CPU_CEILING_FACTOR = 1.3
# F6 plan count of held partitions when known; until then the run reports the
# break-even number that still fits the window.
# The seal at the real receipt count: measured with four receipts here, estimated at
# 0.32 s per receipt row at 40 MB of evidence (about 13 minutes at 2,565 rows). The
# projection and the break-even always use the larger of the two.
SEAL_FULL_SIZE_SECONDS = 780.0
# Wall time may not exceed this multiple of client CPU + backend CPU (the rest is
# waiting: locks, IO). Measured 1.0-1.15; generous so a noisy runner passes while a
# lock-wait or WAL regression does not.
WAIT_FACTOR = 1.6
HELD_PARTITIONS = os.environ.get("BILLING_OPENING_HELD_PARTITIONS")
# Client (pytest process) memory high-water mark: the apply caches are scoped to
# one run, so this must not grow with a long-lived worker's history. Hosted: 0.67 GB
# (macOS counts differently: 1.5 GB locally).
CLIENT_RSS_CEILING = int(
    os.environ.get("BILLING_OPENING_CLIENT_RSS_BYTES", str(1024**3))
)
# Window TOAST may not be rewritten by touches: allow one page-sized slack only.
TOAST_GROWTH_LIMIT = 1_000_000

pytestmark = pytest.mark.skipif(
    not CONTAINER,
    reason="BILLING_OPENING_MEMORY_CONTAINER (the 2 GiB Postgres container) is not set",
)


def _docker(*args: str) -> str:
    return subprocess.run(
        ["docker", *args], check=True, capture_output=True, text=True, timeout=60
    ).stdout.strip()


def container_limit_bytes() -> int:
    return int(_docker("inspect", "-f", "{{.HostConfig.Memory}}", CONTAINER))


def container_oom_max_events() -> int:
    """memory.events ``max``: how often the cgroup hit its limit (reclaim pressure)."""
    done = subprocess.run(
        ["docker", "exec", CONTAINER, "cat", "/sys/fs/cgroup/memory.events"],
        capture_output=True,
        text=True,
        timeout=60,
    )
    for line in done.stdout.splitlines():
        if line.startswith("max "):
            return int(line.split()[1])
    pytest.fail("memory.events is not readable in the container")


def client_rss_bytes() -> int:
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak if sys.platform == "darwin" else peak * 1024


def backend_cpu_seconds(pid: int) -> float:
    """utime + stime of one Postgres backend, from /proc/<pid>/stat in the container."""
    stat = _docker("exec", CONTAINER, "cat", f"/proc/{pid}/stat")
    fields = stat.rsplit(")", 1)[1].split()  # fields[0] is the state (field 3)
    ticks = int(fields[11]) + int(fields[12])
    per_second = int(_docker("exec", CONTAINER, "getconf", "CLK_TCK"))
    return ticks / per_second


@dataclass(frozen=True, slots=True)
class _CalibrationRow:
    kind: str
    key: str
    number: int


def calibrate_client() -> float:
    """CPU seconds of a fixed, stdlib-only client workload (no dotmac_* import).

    It must not share code with what is under test, or a regression there would slow
    the calibration and the measurement together and the ratio would hide it.
    """
    best = None
    for _ in range(2):
        began = time.process_time()
        rows = [_CalibrationRow("invoice", f"key:{i}", i) for i in range(320_000)]
        text_form = json.dumps([[r.kind, r.key, r.number] for r in rows])
        decoded = json.loads(text_form)
        hashlib.sha256(text_form.encode()).hexdigest()
        sorted(decoded, key=lambda entry: entry[1])
        took = time.process_time() - began
        best = took if best is None else min(best, took)
    return best


def calibrate_backend(scratch) -> float:
    """Backend CPU seconds of a fixed SQL workload (hashing, jsonb parse, aggregation)."""
    engine = create_engine(scratch[0])
    best = None
    try:
        with engine.connect() as connection:
            pid = connection.execute(text("SELECT pg_backend_pid()")).scalar_one()
            for _ in range(2):
                began = backend_cpu_seconds(pid)
                connection.execute(
                    text(
                        "SELECT count(*), jsonb_array_length(('[' || string_agg("
                        "to_jsonb(md5(i::text))::text, ',') || ']')::jsonb) "
                        "FROM generate_series(1, 3000000) i"
                    )
                ).all()
                took = backend_cpu_seconds(pid) - began
                best = took if best is None else min(best, took)
    finally:
        engine.dispose()
    return best


def container_peak_bytes() -> int:
    """Highest memory the container's cgroup has charged since it started."""
    for path in (
        "/sys/fs/cgroup/memory.peak",
        "/sys/fs/cgroup/memory/memory.max_usage_in_bytes",
    ):
        done = subprocess.run(
            ["docker", "exec", CONTAINER, "cat", path],
            capture_output=True,
            text=True,
            timeout=60,
        )
        if done.returncode == 0 and done.stdout.strip().isdigit():
            return int(done.stdout.strip())
    pytest.fail("no cgroup peak-memory counter is readable in the container")


class _AnonSampler:
    """High-water mark of the container's anonymous (non-cache) memory.

    ``memory.peak`` counts reclaimable page cache, so it overstates what a
    backend really needed; the kernel evicts cache before it OOM-kills. Anonymous
    memory is what a runaway statement consumes, so it is sampled while the apply
    runs (one docker exec per half second: a statement that holds its memory for longer than
    that is seen; a shorter spike is still bounded by the cgroup peak and the OOM check).
    """

    def __init__(self) -> None:
        self.anon = 0
        self.phase = "setup"
        self.by_phase: dict[str, int] = {}
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _read(self) -> int | None:
        done = subprocess.run(
            ["docker", "exec", CONTAINER, "cat", "/sys/fs/cgroup/memory.stat"],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if done.returncode != 0:
            return None
        for line in done.stdout.splitlines():
            if line.startswith("anon "):
                return int(line.split()[1])
        return None

    def _run(self) -> None:
        while not self.stop.is_set():
            value = self._read()
            if value is not None:
                self.anon = max(self.anon, value)
                self.by_phase[self.phase] = max(self.by_phase.get(self.phase, 0), value)
            self.stop.wait(0.5)

    def __enter__(self) -> _AnonSampler:
        self.thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.stop.set()
        self.thread.join(timeout=60)


@pytest.fixture(scope="module")
def scratch():
    with b._scratch_database((ModulePlane.TENANT,)) as urls:
        with cash._opening_scratch(urls, planes=("tenant",)) as scoped:
            yield scoped


def _admin_scalar(scratch, sql: str, **params):
    engine = create_engine(scratch[0])
    try:
        with engine.connect() as connection:
            return connection.execute(text(sql), params).scalar_one()
    finally:
        engine.dispose()


def _toast_bytes(scratch, table: str) -> int:
    return _admin_scalar(
        scratch,
        "SELECT coalesce(pg_relation_size(c.reltoastrelid), 0) "
        "FROM pg_class c WHERE c.oid = to_regclass(:t)",
        t=f"mod_billing.{table}",
    )


def _merged(first, others):
    parts = (first, *others)
    population = tuple(x for m in parts for x in m.population)
    return replace(
        first,
        population=population,
        dispositions=tuple(x for m in parts for x in m.dispositions),
        controls=tuple(x for m in parts for x in m.controls),
        cash_lots=tuple(x for m in parts for x in m.cash_lots),
        receivables=tuple(x for m in parts for x in m.receivables),
        measures=tuple(x for m in parts for x in m.measures),
        counts=OpeningPopulationCountsV1(len(population), len(population), 0, 0),
    )


def _prune(manifest, *, receivables: int):
    """A partition of the size and item mix the real manifest has.

    The fixture partition carries two invoices and two payments (21 KB); the F6.5
    partitions average 9 KB and 1.67 items. Keep ``receivables`` invoices and one
    payment, with exactly their population and disposition rows (invoice i is discharged by
    payment i, so a second invoice keeps the second payment).
    """
    kept_receivables = manifest.receivables[:receivables]
    kept_lots = manifest.cash_lots[:receivables]  # invoice i is discharged by payment i
    identities = {x.source_identity for x in (*kept_receivables, *kept_lots)}
    receivable = sum(x.residual_minor for x in kept_receivables)
    lot = sum(x.residual_minor for x in kept_lots)
    population = tuple(x for x in manifest.population if x in identities)
    return replace(
        manifest,
        population=population,
        dispositions=tuple(
            x for x in manifest.dispositions if x.identity in identities
        ),
        receivables=kept_receivables,
        cash_lots=kept_lots,
        counts=OpeningPopulationCountsV1(len(population), len(population), 0, 0),
        # The closure ties the controls and measures to the kept items exactly.
        controls=tuple(
            replace(
                c,
                collectible_receivable_minor=receivable,
                open_ar_minor=receivable,
                available_cash_credit_minor=lot,
            )
            for c in manifest.controls
        ),
        measures=tuple(
            replace(
                m,
                document_residual_minor=receivable,
                stored_balance_minor=receivable,
                rebuild_minor=receivable - lot,
                population_rows=len(population),
                transferred_rows=len(population),
            )
            for m in manifest.measures
        ),
    )


def _commands(scratch, scope, url):
    """ADMITTED + HELD_REAL real partitions among PARTITIONS invented ones."""
    real = ADMITTED + HELD_REAL
    with cash._session(scratch, url, scope) as db:
        accounts = [cash._new_account(db, scope) for _ in range(real)]
        commands = [ar._command(db, scope, account) for account in accounts]
        # Invented partitions need no account row: only the manifest pieces are
        # kept, so the (account-bound) target read is stubbed for them.
        with mock.patch.object(
            ar.cash_queries, "get_opening_cash_target", return_value=commands[0].target
        ):
            invented = [
                ar._command(db, scope, uuid4()) for _ in range(PARTITIONS - real)
            ]
        db.rollback()
    # F6.5 mix: every invented partition keeps one invoice and one payment; the
    # first EXTRA keep a second invoice (that sets the byte size).
    invented = [
        replace(c, manifest=_prune(c.manifest, receivables=2 if i < EXTRA else 1))
        for i, c in enumerate(invented)
    ]
    manifest = _merged(
        commands[0].manifest,
        [c.manifest for c in commands[1:]] + [c.manifest for c in invented],
    )
    commands = [replace(command, manifest=manifest) for command in commands]
    for index in range(ADMITTED, real):
        commands[index] = replace(
            commands[index], idempotency_key=f"hold:{accounts[index]}"
        )
    held = {c.partition.account_id for c in invented} | set(accounts[ADMITTED:])
    return commands, held, manifest


def _items(manifest) -> int:
    return len(manifest.receivables) + len(manifest.cash_lots)


def test_opening_apply_seal_and_hold_at_production_scale_fit_2_gib(scratch):
    assert container_limit_bytes() == CAP_BYTES, "Postgres must run capped at 2 GiB"
    started = _admin_scalar(scratch, "SELECT pg_postmaster_start_time()")
    client_cal = calibrate_client()
    backend_cal = calibrate_backend(scratch)
    scope, url = noncash._scope_url(scratch, "tenant")
    commands, held_ids, manifest = _commands(scratch, scope, url)
    assert len(manifest.controls) >= PARTITIONS
    assert _items(manifest) >= MIN_ITEMS

    sampler = _AnonSampler()
    sampler.thread.start()
    sampler.phase = "provision"
    with cash._session(scratch, url, scope) as db:
        cash._prepare_window(db, scope, commands[0], "off")
        db.commit()
    window_toast = _toast_bytes(scratch, "opening_windows")
    stored = _admin_scalar(
        scratch,
        "SELECT max(octet_length(evidence::text)) FROM mod_billing.opening_windows",
    )
    assert stored >= MIN_STORED_BYTES

    # Apply: the admitted partitions, before the seal. The first is cold (it decodes
    # the window); the rest are the steady state the projection and the CPU bounds use.
    receipts, elapsed, cpu, backend = [], [], [], []
    # The ERP CLI applies every partition inside one apply scope; so does this.
    apply_scope = opening_apply_scope()
    apply_scope.__enter__()
    for index, command in enumerate(commands[:ADMITTED]):
        sampler.phase = f"import_{index}"
        began = time.monotonic()
        cpu_began = time.process_time()
        with cash._session(scratch, url, scope) as db:
            pid = db.execute(text("SELECT pg_backend_pid()")).scalar_one()
            backend_began = backend_cpu_seconds(pid)
            receipts.append(
                cash._import_command(
                    db,
                    scope=scope,
                    command=command,
                    verifier=ar.evidence.TrustedVerifier(),
                    version=2,
                )
            )
            db.commit()
            backend.append(backend_cpu_seconds(pid) - backend_began)
        elapsed.append(time.monotonic() - began)
        cpu.append(time.process_time() - cpu_began)
    apply_scope.__exit__(None, None, None)
    assert len({r.receipt_id for r in receipts}) == ADMITTED
    # Read-back at scale, outside the scope (nothing seeded): the stored receipt
    # decodes to exactly the receipt the import returned and wrote.
    with cash._session(scratch, url, scope) as db:
        stored_receipt = get_opening_import_receipt_v2(
            db, scope=scope, receipt_id=receipts[0].receipt_id
        )
    assert stored_receipt == receipts[0]
    receipt_bytes = _admin_scalar(
        scratch,
        "SELECT min(octet_length(evidence::text)) FROM mod_billing.opening_import_receipts",
    )
    assert receipt_bytes >= MIN_STORED_BYTES  # S3 not applied: full copy

    # Seal: every other partition is held, so the seal closes the admitted ones.
    sampler.phase = "seal"
    began = time.monotonic()
    with cash._session(scratch, url, scope) as db:
        holdt._seal(db, scope, held=held_ids)
        db.commit()
    seal_seconds = time.monotonic() - began

    # Hold admission: the real held partitions are admitted after the seal.
    sampler.phase = "hold_admission"
    holds, hold_backend = [], []
    for command in commands[ADMITTED:]:
        began = time.monotonic()
        with cash._session(scratch, url, scope) as db:
            pid = db.execute(text("SELECT pg_backend_pid()")).scalar_one()
            backend_began = backend_cpu_seconds(pid)
            released = holdt._admit(
                db,
                scope,
                command,
                approvals=holdt.Approvals(),
                approval_request_id=None,
            )
            db.commit()
            hold_backend.append(backend_cpu_seconds(pid) - backend_began)
        holds.append(time.monotonic() - began)
        assert released.billing_account_id == command.partition.account_id

    sampler.stop.set()
    sampler.thread.join(timeout=60)
    peak = container_peak_bytes()
    assert (
        _admin_scalar(scratch, "SELECT pg_postmaster_start_time()") == started
    ), "the Postgres server restarted during the apply"
    assert _docker("inspect", "-f", "{{.State.OOMKilled}}", CONTAINER) == "false"
    growth = _toast_bytes(scratch, "opening_windows") - window_toast
    assert growth < TOAST_GROWTH_LIMIT, f"window TOAST grew by {growth} bytes"
    events_max = container_oom_max_events()
    client_rss = client_rss_bytes()

    steady = slice(1, None)
    steady_wall = min(elapsed[steady])
    steady_client_cpu = min(cpu[steady])
    steady_backend_cpu = min(backend[steady])
    hold_seconds = min(holds)
    # One projection for the whole window: every partition at the steady-state receipt
    # time, the seal, and every held-partition admission. H is the F6 plan count when
    # known; until then the report carries the break-even H that still fits.
    held = int(HELD_PARTITIONS) if HELD_PARTITIONS is not None else 0
    seal_term = max(seal_seconds, SEAL_FULL_SIZE_SECONDS)
    fixed = steady_wall * PARTITIONS + seal_term
    projected_hours = (fixed + held * hold_seconds) / 3600
    break_even_held = max(0, int((WINDOW_HOURS * 3600 - fixed) // hold_seconds))
    report = {
        "partitions_in_manifest": len(manifest.controls),
        "items_in_manifest": _items(manifest),
        "stored_window_evidence_bytes": stored,
        "receipts_imported": len(receipts),
        "seconds_per_receipt": [round(x, 1) for x in elapsed],
        "client_cpu_seconds_per_receipt": [round(x, 1) for x in cpu],
        "backend_cpu_seconds_per_receipt": [round(x, 1) for x in backend],
        "steady_min_wall_seconds": round(steady_wall, 1),
        "steady_min_client_cpu_seconds": round(steady_client_cpu, 1),
        "steady_min_backend_cpu_seconds": round(steady_backend_cpu, 1),
        "client_calibration_seconds": round(client_cal, 3),
        "backend_calibration_seconds": round(backend_cal, 3),
        "client_cost_ratio": round(steady_client_cpu / client_cal, 2),
        "backend_cost_ratio": round(steady_backend_cpu / backend_cal, 2),
        "client_cost_ratio_ceiling": (
            None
            if CLIENT_COST_BASELINE is None
            else round(CLIENT_COST_BASELINE * CPU_CEILING_FACTOR, 2)
        ),
        "backend_cost_ratio_ceiling": (
            None
            if BACKEND_COST_BASELINE is None
            else round(BACKEND_COST_BASELINE * CPU_CEILING_FACTOR, 2)
        ),
        "seal_seconds": round(seal_seconds, 1),
        "seal_seconds_used_in_projection": round(seal_term, 1),
        "steady_wall_over_cpu": round(
            steady_wall / (steady_client_cpu + steady_backend_cpu), 2
        ),
        "hold_admission_seconds": [round(x, 1) for x in holds],
        "hold_admission_backend_cpu_seconds": [round(x, 1) for x in hold_backend],
        "held_partitions_assumed": held,
        "projected_total_hours": round(projected_hours, 2),
        "break_even_held_partitions_for_10h": break_even_held,
        "window_toast_growth_bytes": growth,
        "container_cap_bytes": CAP_BYTES,
        "container_peak_bytes": peak,
        "container_memory_events_max": events_max,
        "client_rss_peak_bytes": client_rss,
        "container_anon_peak_sampled_bytes": sampler.anon,
        "anon_peak_by_phase_bytes": sampler.by_phase,
    }
    print("OPENING_MEMORY_REPORT " + json.dumps(report, sort_keys=True))
    print(
        "OPENING_TIMING_PROJECTION "
        f"{PARTITIONS} x {steady_wall:.1f} s steady receipt + {seal_term:.0f} s seal "
        f"(measured {seal_seconds:.1f} s with {ADMITTED} receipts, full-size estimate "
        f"{SEAL_FULL_SIZE_SECONDS:.0f} s) "
        f"+ {held} x {hold_seconds:.1f} s held admission = {projected_hours:.2f} h "
        f"(window {WINDOW_HOURS:.0f} h; break-even held partitions {break_even_held})"
    )
    target = os.environ.get("BILLING_OPENING_MEMORY_REPORT")
    if target:
        with open(target, "w") as handle:
            json.dump(report, handle, sort_keys=True, indent=2)
    # Anonymous memory is what a runaway statement consumes; page cache is
    # reclaimable (the cgroup peak, reported above, includes it).
    assert sampler.anon > 0, "no anonymous-memory samples were read"
    assert sampler.anon < CAP_BYTES * 0.75, f"anon memory peaked at {sampler.anon}"
    assert events_max == 0, f"the cgroup hit its memory limit {events_max} times"
    assert client_rss < CLIENT_RSS_CEILING, f"client peak RSS {client_rss}"

    assert steady_wall <= WAIT_FACTOR * (steady_client_cpu + steady_backend_cpu), report
    # CPU cost relative to the same job's calibration, minimum over the steady receipts.
    if CLIENT_COST_BASELINE is not None:
        assert (
            steady_client_cpu / client_cal <= CLIENT_COST_BASELINE * CPU_CEILING_FACTOR
        ), report
    if BACKEND_COST_BASELINE is not None:
        assert (
            steady_backend_cpu / backend_cal
            <= BACKEND_COST_BASELINE * CPU_CEILING_FACTOR
        ), report


# ---------------------------------------------------------------------------
# Seal-time closure at the real receipt count (review G2).
#
# The seal calls ``opening_closure_defects`` over every admitted account, and the
# function reads each import receipt's evidence. The gate above seals with two
# receipts; this inserts one receipt row per partition directly (guards and FKs
# off for the insert only, in a scratch database) and runs both overloads over
# all of them under the same 2 GiB cap. Each row's evidence is padded to
# EVIDENCE_PAD_BYTES of distinct text: 2,565 rows of 256 KB parsed at once would
# need over 7 GB, so any per-row parse that accumulates instead of being released
# fails here. (A full 23 MB manifest per row is 59 GB and cannot be stored in CI.)
# ---------------------------------------------------------------------------
RECEIPT_ROWS = 2565
EVIDENCE_PAD_BYTES = 262_144


@pytest.fixture(scope="module")
def scratch_both():
    with b._scratch_database((ModulePlane.TENANT, ModulePlane.PLATFORM)) as urls:
        yield urls


def _closure_inputs(rows: int):
    accounts = [str(uuid4()) for _ in range(rows)]
    controls = [
        {
            "partition": {"account_id": a},
            "collectible_receivable_minor": 1000,
            "unapplied_customer_credit_minor": 0,
            "prepaid_funding_reserved_minor": 0,
        }
        for a in accounts
    ]
    measures = [
        {
            "partition": {"account_id": a},
            "document_residual_minor": 1000,
            "stored_balance_minor": 1000,
            "rebuild_minor": 600,
        }
        for a in accounts
    ]
    return accounts, {"controls": controls, "measures": measures, "cash_lots": []}


_RECEIPT_SQL = """
INSERT INTO mod_billing.{table} (id, {tenant_col} billing_account_id, posting_group_id,
  currency, minor_units, evidence_digest, evidence, recorded_at, receipt_kind,
  manifest_fingerprint, request_identity, request_digest, total_residual,
  expected_target_fingerprint, expected_target_watermark, migration_authority_ref)
SELECT gen_random_uuid(), {tenant_val} a, gen_random_uuid(), 'NGN', 2, repeat('a', 64),
  json_build_object(
    'total_receivable', json_build_object('amount', '10.00', 'minor_units', 2),
    'total_residual', json_build_object('amount', '4.00', 'minor_units', 2),
    'pad', repeat(md5(a::text), :pad / 32))::json,
  now(), 'import', repeat('b', 64), 'req-' || a::text, repeat('c', 64), 4.00,
  repeat('d', 64), 'none', 'authority'
FROM unnest(CAST(:accounts AS uuid[])) a
"""


def _insert_receipts(scratch_both, *, platform: bool, accounts, tenant_id):
    table = (
        "platform_opening_import_receipts" if platform else "opening_import_receipts"
    )
    sql = _RECEIPT_SQL.format(
        table=table,
        tenant_col="" if platform else "tenant_id,",
        tenant_val="" if platform else ":tenant,",
    )
    admin = create_engine(
        b._url_for(b._superuser_url(), make_url(scratch_both[0]).database)
    )
    try:
        with admin.begin() as connection:
            # Superuser, this transaction only: no guard or FK trigger fires, so
            # evidence-bearing rows can be generated in bulk.
            connection.execute(text("SET LOCAL session_replication_role = replica"))
            params = {"pad": EVIDENCE_PAD_BYTES, "accounts": accounts}
            if not platform:
                params["tenant"] = tenant_id
            connection.execute(text(sql), params)
    finally:
        admin.dispose()


@pytest.mark.parametrize("platform", [False, True], ids=["tenant", "platform"])
def test_closure_defects_over_every_receipt_stay_flat_in_memory(scratch_both, platform):
    assert container_limit_bytes() == CAP_BYTES, "Postgres must run capped at 2 GiB"
    tenant = b._create_tenants(scratch_both[0], 1)[0]
    accounts, manifest = _closure_inputs(RECEIPT_ROWS)
    _insert_receipts(
        scratch_both, platform=platform, accounts=accounts, tenant_id=tenant
    )
    identity = uuid4()
    args = {"w": identity, "m": json.dumps(manifest), "a": accounts}
    call = (
        "SELECT mod_billing.opening_closure_defects(:t, :w, CAST(:m AS jsonb), CAST(:a AS text[]), false)"
        if not platform
        else "SELECT mod_billing.opening_closure_defects(:w, CAST(:m AS jsonb), CAST(:a AS text[]), false)"
    )
    if not platform:
        args["t"] = tenant
    admin = create_engine(
        b._url_for(b._superuser_url(), make_url(scratch_both[0]).database)
    )
    sampler = _AnonSampler()
    sampler.thread.start()
    try:
        with admin.connect() as connection:
            began = time.monotonic()
            closed = connection.execute(text(call), args).scalar_one()
            seconds = time.monotonic() - began
            # Negative control: the function really evaluates every receipt row.
            manifest["controls"][0]["collectible_receivable_minor"] = 999
            args["m"] = json.dumps(manifest)
            defects = connection.execute(text(call), args).scalar_one()
    finally:
        sampler.stop.set()
        sampler.thread.join(timeout=60)
        admin.dispose()
    assert closed == 0 and defects == 1, (closed, defects)
    report = {
        "closure_rows": RECEIPT_ROWS,
        "closure_plane": "platform" if platform else "tenant",
        "closure_seconds": round(seconds, 1),
        "closure_anon_peak_sampled_bytes": sampler.anon,
        "container_memory_events_max": container_oom_max_events(),
    }
    print("OPENING_CLOSURE_REPORT " + json.dumps(report, sort_keys=True))
    assert sampler.anon > 0
    assert sampler.anon < CAP_BYTES * 0.5, f"closure anon peak {sampler.anon}"
    assert report["container_memory_events_max"] == 0
    assert _docker("inspect", "-f", "{{.State.OOMKilled}}", CONTAINER) == "false"
    assert seconds < 300, f"closure over {RECEIPT_ROWS} receipts took {seconds:.0f} s"
