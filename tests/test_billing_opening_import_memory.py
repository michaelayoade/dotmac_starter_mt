"""Opening import at production manifest scale under a 2 GiB Postgres (bi_0023).

Billing 0.1.0a16 stored the whole window manifest in every receipt and the
guards re-parsed it once per check, so one receipt INSERT needed several GB in a
single backend. This proves the fixed guards at production scale: a synthetic
manifest of at least 25 MB over many partitions, real receipts for two of them,
against a Postgres whose container is capped at 2 GiB.

The cap is a property of the database server, not of the test, so the scale
proof only runs when ``BILLING_OPENING_MEMORY_CONTAINER`` names the capped
Postgres container (the dedicated ``billing-opening-memory`` CI job sets it;
see docs/runbooks/billing-opening-memory-gate.md). In the ordinary integration
job it is skipped, and the refusal canaries in
``test_billing_opening_guard_refusals_pg.py`` keep running there.

Everything is invented: identities are random UUIDs and amounts are fixture
amounts. Nothing derives from customer data.
"""

from __future__ import annotations

# SQL identifiers are closed Billing plane/table names.
# ruff: noqa: S608, S603, S607, E501
import json
import math
import os
import subprocess
import time
from dataclasses import replace
from unittest import mock
from uuid import uuid4

import pytest
from dotmac_billing.opening_contracts import OpeningPopulationCountsV1
from dotmac_billing.opening_receivable_validation import _payload
from dotmac_kernel.planes import ModulePlane
from sqlalchemy import create_engine, text

from tests import test_billing_isolation as b
from tests import test_billing_non_cash_credit as noncash
from tests import test_billing_opening_cash_import as cash
from tests import test_billing_opening_receivable_import as ar

CONTAINER = os.environ.get("BILLING_OPENING_MEMORY_CONTAINER")
CAP_BYTES = 2 * 1024**3
TARGET_MANIFEST_BYTES = 25_000_000  # ~25 MB, the production window manifest is ~23.5 MB
MIN_STORED_BYTES = 20_000_000  # stored (compact) evidence; production is ~23.5 MB
MIN_PARTITIONS = 4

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


def _size(manifest) -> int:
    return len(json.dumps(_payload(manifest), default=str))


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


def _padded_commands(scratch, scope, url):
    """Two real partitions plus enough invented ones to reach the target size."""
    with cash._session(scratch, url, scope) as db:
        accounts = [cash._new_account(db, scope) for _ in range(2)]
        commands = [ar._command(db, scope, account) for account in accounts]
        per_partition = _size(commands[0].manifest)
        wanted = max(
            MIN_PARTITIONS, math.ceil(TARGET_MANIFEST_BYTES * 1.15 / per_partition)
        )
        # Invented partitions need no account row: only the manifest pieces are
        # kept, so the (account-bound) target read is stubbed for them.
        with mock.patch.object(
            ar.cash_queries, "get_opening_cash_target", return_value=commands[0].target
        ):
            extra = [ar._command(db, scope, uuid4()).manifest for _ in range(wanted)]
        db.rollback()
    manifest = _merged(commands[0].manifest, [commands[1].manifest, *extra])
    return [replace(command, manifest=manifest) for command in commands], wanted + 2


def test_receipts_at_production_manifest_scale_fit_a_2_gib_postgres(scratch):
    assert container_limit_bytes() == CAP_BYTES, "Postgres must run capped at 2 GiB"
    started = _admin_scalar(scratch, "SELECT pg_postmaster_start_time()")
    scope, url = noncash._scope_url(scratch, "tenant")
    commands, partitions = _padded_commands(scratch, scope, url)
    manifest_bytes = _size(commands[0].manifest)
    assert manifest_bytes >= TARGET_MANIFEST_BYTES
    assert partitions >= MIN_PARTITIONS

    with cash._session(scratch, url, scope) as db:
        cash._prepare_window(db, scope, commands[0], "off")
        db.commit()
    window_toast_after_provision = _toast_bytes(scratch, "opening_windows")
    stored = _admin_scalar(
        scratch,
        "SELECT max(octet_length(evidence::text)) FROM mod_billing.opening_windows",
    )
    assert stored >= MIN_STORED_BYTES

    receipts = []
    elapsed = []
    for command in commands:
        began = time.monotonic()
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
    assert len({r.receipt_id for r in receipts}) == 2

    peak = container_peak_bytes()
    assert (
        _admin_scalar(scratch, "SELECT pg_postmaster_start_time()") == started
    ), "the Postgres server restarted during the import"
    assert _docker("inspect", "-f", "{{.State.OOMKilled}}", CONTAINER) == "false"
    receipt_manifest_bytes = _admin_scalar(
        scratch,
        "SELECT min(octet_length(evidence::text)) FROM mod_billing.opening_import_receipts",
    )
    assert receipt_manifest_bytes >= MIN_STORED_BYTES  # S3 not applied: full copy
    # S2: the window's TOAST must not be rewritten by the per-row window touches.
    growth = _toast_bytes(scratch, "opening_windows") - window_toast_after_provision
    assert growth < manifest_bytes // 4, f"window TOAST grew by {growth} bytes"
    assert peak < CAP_BYTES * 0.9, f"container peak {peak} is within 10% of the cap"

    report = {
        "manifest_json_bytes": manifest_bytes,
        "stored_window_evidence_bytes": stored,
        "partitions_in_manifest": partitions,
        "receipts_imported": len(receipts),
        "seconds_per_receipt": [round(x, 1) for x in elapsed],
        "window_toast_growth_bytes": growth,
        "container_cap_bytes": CAP_BYTES,
        "container_peak_bytes": peak,
    }
    print("OPENING_MEMORY_REPORT " + json.dumps(report, sort_keys=True))
    target = os.environ.get("BILLING_OPENING_MEMORY_REPORT")
    if target:
        with open(target, "w") as handle:
            json.dump(report, handle, sort_keys=True, indent=2)
