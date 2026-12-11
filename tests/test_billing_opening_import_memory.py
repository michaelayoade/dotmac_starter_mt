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
import json
import os
import subprocess
import threading
import time
from dataclasses import replace
from unittest import mock
from uuid import uuid4

import pytest
from dotmac_billing.opening_contracts import OpeningPopulationCountsV1
from dotmac_kernel.planes import ModulePlane
from sqlalchemy import create_engine, text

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
# Per-receipt apply time. The hosted runner has two shared vCPUs that Postgres
# and the test both use, so wall time is noisy (63-93 s for the same receipt);
# the client CPU seconds (time.process_time, decode and validation) are what the
# apply-time fix changed, so they carry the tight bound. 0.1.0a16 spent roughly
# 55 s of client CPU per receipt locally and ~99 s wall on the runner.
RECEIPT_SECONDS_CEILING = float(
    os.environ.get("BILLING_OPENING_RECEIPT_SECONDS", "150")
)
RECEIPT_CPU_CEILING = float(os.environ.get("BILLING_OPENING_RECEIPT_CPU_SECONDS", "40"))
PROJECTED_HOURS_CEILING = float(os.environ.get("BILLING_OPENING_PROJECTED_HOURS", "80"))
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
    """Three real partitions (two admitted, one held) among PARTITIONS invented ones."""
    with cash._session(scratch, url, scope) as db:
        accounts = [cash._new_account(db, scope) for _ in range(3)]
        commands = [ar._command(db, scope, account) for account in accounts]
        # Invented partitions need no account row: only the manifest pieces are
        # kept, so the (account-bound) target read is stubbed for them.
        with mock.patch.object(
            ar.cash_queries, "get_opening_cash_target", return_value=commands[0].target
        ):
            invented = [ar._command(db, scope, uuid4()) for _ in range(PARTITIONS - 3)]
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
    commands[2] = replace(commands[2], idempotency_key=f"hold:{accounts[2]}")
    held = {c.partition.account_id for c in invented} | {accounts[2]}
    return commands, held, manifest


def _items(manifest) -> int:
    return len(manifest.receivables) + len(manifest.cash_lots)


def test_opening_apply_seal_and_hold_at_production_scale_fit_2_gib(scratch):
    assert container_limit_bytes() == CAP_BYTES, "Postgres must run capped at 2 GiB"
    started = _admin_scalar(scratch, "SELECT pg_postmaster_start_time()")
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

    # Apply: the two admitted partitions, before the seal.
    receipts, elapsed = [], []
    cpu = []
    for index, command in enumerate(commands[:2]):
        sampler.phase = f"import_{index}"
        began = time.monotonic()
        cpu_began = time.process_time()
        with cash._session(scratch, url, scope) as db:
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
        elapsed.append(time.monotonic() - began)
        cpu.append(time.process_time() - cpu_began)
    assert len({r.receipt_id for r in receipts}) == 2
    receipt_bytes = _admin_scalar(
        scratch,
        "SELECT min(octet_length(evidence::text)) FROM mod_billing.opening_import_receipts",
    )
    assert receipt_bytes >= MIN_STORED_BYTES  # S3 not applied: full copy

    # Seal: every other partition is held, so the seal closes the two admitted ones.
    sampler.phase = "seal"
    began = time.monotonic()
    with cash._session(scratch, url, scope) as db:
        holdt._seal(db, scope, held=held_ids)
        db.commit()
    seal_seconds = time.monotonic() - began

    # Hold admission: the one real held partition is admitted after the seal.
    sampler.phase = "hold_admission"
    began = time.monotonic()
    with cash._session(scratch, url, scope) as db:
        released = holdt._admit(
            db,
            scope,
            commands[2],
            approvals=holdt.Approvals(),
            approval_request_id=None,
        )
        db.commit()
    hold_seconds = time.monotonic() - began
    assert released.billing_account_id == commands[2].partition.account_id

    sampler.stop.set()
    sampler.thread.join(timeout=60)
    peak = container_peak_bytes()
    assert (
        _admin_scalar(scratch, "SELECT pg_postmaster_start_time()") == started
    ), "the Postgres server restarted during the apply"
    assert _docker("inspect", "-f", "{{.State.OOMKilled}}", CONTAINER) == "false"
    growth = _toast_bytes(scratch, "opening_windows") - window_toast
    assert growth < TOAST_GROWTH_LIMIT, f"window TOAST grew by {growth} bytes"
    mean_receipt = sum(elapsed) / len(elapsed)
    projected_hours = mean_receipt * PARTITIONS / 3600
    report = {
        "partitions_in_manifest": len(manifest.controls),
        "items_in_manifest": _items(manifest),
        "stored_window_evidence_bytes": stored,
        "receipts_imported": len(receipts),
        "seconds_per_receipt": [round(x, 1) for x in elapsed],
        "mean_seconds_per_receipt": round(mean_receipt, 1),
        "client_cpu_seconds_per_receipt": [round(x, 1) for x in cpu],
        "receipt_seconds_ceiling": RECEIPT_SECONDS_CEILING,
        "receipt_client_cpu_ceiling": RECEIPT_CPU_CEILING,
        "projected_client_cpu_hours_for_2565": round(
            sum(cpu) / len(cpu) * PARTITIONS / 3600, 1
        ),
        "projected_apply_hours_for_2565": round(projected_hours, 1),
        "seal_seconds": round(seal_seconds, 1),
        "hold_admission_seconds": round(hold_seconds, 1),
        "window_toast_growth_bytes": growth,
        "container_cap_bytes": CAP_BYTES,
        "container_peak_bytes": peak,
        "container_anon_peak_sampled_bytes": sampler.anon,
        "anon_peak_by_phase_bytes": sampler.by_phase,
    }
    print("OPENING_MEMORY_REPORT " + json.dumps(report, sort_keys=True))
    target = os.environ.get("BILLING_OPENING_MEMORY_REPORT")
    if target:
        with open(target, "w") as handle:
            json.dump(report, handle, sort_keys=True, indent=2)
    # Anonymous memory is what a runaway statement consumes; page cache is
    # reclaimable (the cgroup peak, reported below, includes it).
    assert sampler.anon > 0, "no anonymous-memory samples were read"
    assert sampler.anon < CAP_BYTES * 0.75, f"anon memory peaked at {sampler.anon}"
    assert peak < CAP_BYTES, f"container peak {peak} reached the cap"

    # Apply time: the ceiling on one receipt and what it projects to for 2,565.
    assert max(cpu) <= RECEIPT_CPU_CEILING, report
    assert max(elapsed) <= RECEIPT_SECONDS_CEILING, report
    assert projected_hours <= PROJECTED_HOURS_CEILING, report
