"""``opening_apply_scope()`` must not make a long apply run grow with its history.

The scope keeps decoded evidence and a validation memo for the whole partition loop
(so the window decodes once). Both hold references, so this imports many partitions
inside one scope and bounds the per-partition growth of the Python heap after the
first few partitions have warmed the caches.
"""

from __future__ import annotations

import gc
import tracemalloc
from dataclasses import replace
from unittest import mock
from uuid import uuid4

import pytest
from dotmac_billing import _opening_values
from dotmac_billing.opening_queries import opening_apply_scope
from dotmac_kernel.planes import ModulePlane

from tests import test_billing_isolation as b
from tests import test_billing_non_cash_credit as noncash
from tests import test_billing_opening_cash_import as cash
from tests import test_billing_opening_import_memory as gate
from tests import test_billing_opening_receivable_import as ar

PARTITIONS = 20
INVENTED = 40
WARM = 8
# Bytes per partition after warm-up. Measured 0.68 MB without any apply scope (the
# SQLAlchemy statement caches, which are not ours) and 0.72 MB inside one, so the
# scope adds about 40 KB per partition; a retained manifest graph would add tens of
# megabytes. The bound leaves room for runner noise but not for that.
GROWTH_PER_PARTITION = 1_200_000
# Validation-memo entries added per partition (its own receipt, bases and lots).
MEMO_ENTRIES_PER_PARTITION = 2_000


@pytest.fixture(scope="module")
def scratch():
    with b._scratch_database((ModulePlane.TENANT,)) as urls:
        with cash._opening_scratch(urls, planes=("tenant",)) as scoped:
            yield scoped


def test_heap_growth_per_partition_stays_small_inside_one_apply_scope(scratch):
    scope, url = noncash._scope_url(scratch, "tenant")
    with cash._session(scratch, url, scope) as db:
        accounts = [cash._new_account(db, scope) for _ in range(PARTITIONS)]
        commands = [ar._command(db, scope, account) for account in accounts]
        with mock.patch.object(
            ar.cash_queries, "get_opening_cash_target", return_value=commands[0].target
        ):
            invented = [ar._command(db, scope, uuid4()) for _ in range(INVENTED)]
        db.rollback()
    invented = [
        replace(c, manifest=gate._prune(c.manifest, receivables=1)) for c in invented
    ]
    manifest = gate._merged(
        commands[0].manifest,
        [c.manifest for c in commands[1:]] + [c.manifest for c in invented],
    )
    commands = [replace(c, manifest=manifest) for c in commands]
    with cash._session(scratch, url, scope) as db:
        cash._prepare_window(db, scope, commands[0], "off")
        db.commit()

    traced = {}
    memo_sizes = {}
    tracemalloc.start()
    try:
        with opening_apply_scope():
            for index, command in enumerate(commands):
                with cash._session(scratch, url, scope) as db:
                    cash._import_command(
                        db,
                        scope=scope,
                        command=command,
                        verifier=ar.evidence.TrustedVerifier(),
                        version=2,
                    )
                    db.commit()
                if index in (WARM, PARTITIONS - 1):
                    gc.collect()
                    traced[index] = tracemalloc.get_traced_memory()[0]
                    memo_sizes[index] = len(_opening_values._MEMO.get())
    finally:
        tracemalloc.stop()
    per_partition = (traced[PARTITIONS - 1] - traced[WARM]) / (PARTITIONS - 1 - WARM)
    print(f"APPLY_SCOPE_GROWTH_PER_PARTITION_BYTES {per_partition:.0f}")
    assert per_partition < GROWTH_PER_PARTITION, per_partition
    memo_growth = (memo_sizes[PARTITIONS - 1] - memo_sizes[WARM]) / (
        PARTITIONS - 1 - WARM
    )
    print(f"APPLY_SCOPE_MEMO_ENTRIES_PER_PARTITION {memo_growth:.0f}")
    assert memo_growth < MEMO_ENTRIES_PER_PARTITION, memo_growth
