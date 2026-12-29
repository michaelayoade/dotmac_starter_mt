"""Faults found in the review of step 1, and the breaks no test noticed.

On PostgreSQL, with the made-up kind of `tests/test_imports_engine_pg.py`.
"""

from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import io
import os
import shutil
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import dotmac_imports as imports
import pytest
from dotmac_imports import (
    CancelRefused,
    ColumnMapping,
    FileBeingApplied,
    ImportIssue,
    ImportMode,
    ImportRefused,
    ImportsError,
    PartitionClaimLost,
    PartitionDescriptor,
    PromotionRefused,
    RowRejected,
    RunStatus,
    RunTakenOver,
    SourceDocument,
    SourceMismatch,
    WriterCommitted,
    apply_atomic,
    apply_claimed_partition,
    claim_partition,
    create_dry_run,
    get_run,
    iter_csv_partitions,
    promote,
    read_claimed_partition,
    register_partition_plan,
    run_atomic_apply,
    start_atomic_apply,
    validate_claimed_partition,
    validate_next_chunk,
)
from dotmac_kernel.planes import ModulePlane, ModulePlaneSelection
from dotmac_kernel.resource_api import ResourceUnavailableError
from dotmac_kernel.signed_in import SignedInPerson
from sqlalchemy import create_engine, event, text
from sqlalchemy.exc import DBAPIError, IntegrityError, ProgrammingError
from sqlalchemy.orm import Session

from tests import test_imports_engine_pg as engine
from tests.imports_kit import (
    PRICE_RIGHT,
    RIGHT,
    SEE_ALL_PERMISSION,
    amount_check,
    composed,
    fields,
    make_kind,
)
from tests.test_imports_engine_pg import (
    ASSEMBLY_VERSIONS,
    IMPORTS_VERSIONS,
    KERNEL_VERSIONS,
    KIND,
    NUMBERING_VERSIONS,
    REPO_ROOT,
    Gate,
    Legacy,
    Shop,
    _as_superuser,
    _file,
    _finish,
    _in_thread,
    _legacy_data,
    _numbered,
    _scratch,
    _superuser_url,
    _upgrade,
    _url_for,
)

database, shop = engine.database, engine.shop  # the same fixtures

_OTHER = "widgets.other"
GONE = ImportIssue("gave_up", "the job was given up")


# ── helpers ─────────────────────────────────────────────────────────────────


def _insert(context: Any, reference: str) -> None:
    context.db.execute(
        text(
            "INSERT INTO widgets.items (tenant_id, reference, amount, number) "
            "VALUES (:t, :r, 1, 'PROBE')"
        ),
        {"t": context.tenant_id, "r": reference},
    )


def _dead_atomic(shop: Any, data: bytes) -> tuple[uuid.UUID, uuid.UUID]:
    """A job is queued, commits its start, and dies."""
    applied = shop.promoted(data)
    work = uuid.uuid4()
    with shop.tx() as db:
        assert imports.assign_work(db, shop.caller, run_id=applied, work_id=work)
        start_atomic_apply(db, shop.caller, run_id=applied)
    return applied, work


def _give_up(
    shop: Any, run_id: uuid.UUID, work: uuid.UUID, tenant: uuid.UUID | None = None
) -> bool:
    with shop.tx() as db:
        return imports.give_up_run(
            db,
            tenant_id=tenant or shop.tenant_id,
            run_id=run_id,
            work_id=work,
            reason=GONE,
        )


def _row(shop: Any, run_id: uuid.UUID, columns: str) -> Any:
    with shop.tx() as db:
        found = db.execute(
            text("SELECT * FROM mod_imports.import_runs WHERE id = :id"),
            {"id": run_id},
        ).one()
        return tuple(found._mapping[name.strip()] for name in columns.split(","))


def _parts(
    shop: Any, data: bytes, rows: int = 1
) -> tuple[uuid.UUID, SourceDocument, dict[uuid.UUID, bytes]]:
    source = SourceDocument(
        file_id=uuid.uuid4(), checksum_sha256=hashlib.sha256(data).hexdigest()
    )
    stored: dict[uuid.UUID, bytes] = {}
    plan = []
    for part in iter_csv_partitions(
        source, open_source=lambda: io.BytesIO(data), partition_rows=rows
    ):
        file_id = uuid.uuid4()
        stored[file_id] = part.data
        plan.append(
            PartitionDescriptor(
                part.ordinal,
                part.start_row,
                part.row_count,
                file_id,
                part.checksum_sha256,
                len(part.data),
            )
        )
    with shop.tx() as db:
        run = create_dry_run(
            db,
            shop.caller,
            kind=KIND,
            source=source,
            mapping=ColumnMapping((("amount", "Amount Paid"), ("reference", "Ref No"))),
            mode=ImportMode.GOOD_ROWS,
        )
        register_partition_plan(
            db, shop.caller, run_id=run.id, source=source, descriptors=plan
        )
    return run.id, source, stored


def _claim(shop: Any, run_id: uuid.UUID, stored: Any) -> Any:
    with shop.tx() as db:
        claim = claim_partition(db, shop.caller, run_id=run_id)
    if claim is None:
        return None
    return read_claimed_partition(claim, open_partition=lambda f: io.BytesIO(stored[f]))


def _settle(shop: Any, run_id: uuid.UUID, stored: Any, settle: Any) -> None:
    while (prepared := _claim(shop, run_id, stored)) is not None:
        with shop.tx() as db:
            settle(db, shop.caller, prepared)


def _applied_parts(shop: Any, data: bytes) -> tuple[uuid.UUID, Any]:
    run_id, source, stored = _parts(shop, data)
    _settle(shop, run_id, stored, validate_claimed_partition)
    with shop.tx() as db:
        return promote(db, shop.caller, run_id=run_id, source=source).run.id, stored


@contextmanager
def _run_held(shop: Any, run_id: uuid.UUID) -> Iterator[None]:
    """A worker is busy with this run."""
    with shop.tx() as db:
        db.execute(
            text(
                "SELECT 1 FROM mod_imports.import_runs WHERE id = :id "
                "FOR NO KEY UPDATE"
            ),
            {"id": run_id},
        )
        yield


def _ask_directly(shop: Any, run_id: uuid.UUID) -> None:
    """A stored request with nobody having acted on it yet."""
    _as_superuser(
        shop.url,
        "INSERT INTO mod_imports.import_cancel_requests (id, tenant_id, run_id, "
        "requested_by) VALUES (gen_random_uuid(), :tenant, :run, :by)",
        tenant=shop.tenant_id,
        run=run_id,
        by=str(shop.caller.person_id),
    )


# ── 1. giving up ────────────────────────────────────────────────────────────


def test_f01_a_dead_run_is_ended_after_the_starter_lost_the_right(shop: Shop) -> None:
    data = _file("R-1,1")
    with composed(shop.kind()):
        applied, work = _dead_atomic(shop, data)
        shop.people.rights.pop(shop.caller.person_id)
        assert _give_up(shop, applied, work)
        ended = _row(shop, applied, "status, file_claimed, error_code, error_message")
    assert ended == ("failed", False, "gave_up", "the job was given up")


def test_f01_a_kind_that_is_gone_and_a_second_delivery(shop: Shop) -> None:
    data = _file("R-1,1")
    with composed(shop.kind()):
        applied, work = _dead_atomic(shop, data)
    with composed():
        assert _give_up(shop, applied, work) is True
        assert _give_up(shop, applied, work) is False


def test_f01_only_the_current_job_of_an_unfinished_run_is_given_up(
    shop: Shop, database: tuple[str, str]
) -> None:
    data = _file("R-1,1")
    with composed(shop.kind()):
        applied, first = _dead_atomic(shop, data)
        second = uuid.uuid4()
        with shop.tx() as db:
            assert imports.assign_work(db, shop.caller, run_id=applied, work_id=second)
        stranger = Shop(database)
        assert not _give_up(shop, applied, first)
        assert not _give_up(stranger, applied, second)
        stranger.engine.dispose()
        assert _row(shop, applied, "status") == ("running",)
        assert shop.atomic(applied, data).status == RunStatus.COMPLETED
        assert not _give_up(shop, applied, second)
        with shop.tx() as db:
            assert not imports.assign_work(
                db, shop.caller, run_id=applied, work_id=uuid.uuid4()
            )
        assert _row(shop, applied, "status, work_id") == ("completed", second)


def test_f01_a_given_up_good_rows_run_says_records_may_be_saved(shop: Shop) -> None:
    data = _file("R-1,1", "R-2,1")
    with composed(shop.kind()):
        applied = shop.promoted(data, ImportMode.GOOD_ROWS)
        work = uuid.uuid4()
        with shop.tx() as db:
            imports.assign_work(db, shop.caller, run_id=applied, work_id=work)
        shop.chunk(applied, data, size=1)
        assert _give_up(shop, applied, work)
        ended = _row(shop, applied, "ok_rows, file_claimed, error_message")
    assert ended == (1, False, "the job was given up; records may have been saved")
    assert shop.references() == ["R-1"]


@pytest.mark.parametrize(
    ("reason", "kept"),
    [
        # Fits whole with the warning: exactly the limit.
        ("a" * 471, "a" * 471 + "; records may have been saved"),
        # One longer: the warning stays, and no part of the reason is kept.
        ("a" * 466 + "C-0001", "records may have been saved"),
        ("a" * 500, "records may have been saved"),
    ],
    ids=["fits_with_the_warning", "one_too_long", "as_long_as_allowed"],
)
def test_a_given_up_good_rows_run_always_warns_and_never_cuts_the_reason(
    shop: Shop, reason: str, kept: str
) -> None:
    data = _file("R-1,1", "R-2,1")
    with composed(shop.kind()):
        applied = shop.promoted(data, ImportMode.GOOD_ROWS)
        work = uuid.uuid4()
        with shop.tx() as db:
            imports.assign_work(db, shop.caller, run_id=applied, work_id=work)
        with shop.tx() as db:
            assert imports.give_up_run(
                db,
                tenant_id=shop.tenant_id,
                run_id=applied,
                work_id=work,
                reason=ImportIssue("worker_failed", reason),
            )
        ended = _row(shop, applied, "error_code, error_message")
    assert ended == ("worker_failed", kept)


@pytest.mark.parametrize("mode", list(ImportMode))
def test_f01_a_right_taken_away_ends_the_import_without_raising(
    shop: Shop, mode: ImportMode
) -> None:
    data = _file("R-1,1", "R-2,1")
    with composed(shop.kind()):
        applied = shop.promoted(data, mode)
        other = shop.people.add()
        shop.people.rights[shop.caller.person_id] = set()
        with pytest.raises(ImportRefused), shop.tx() as db:  # changes nothing
            start_atomic_apply(db, other, run_id=applied)
        assert _row(shop, applied, "status") == ("pending",)
        if mode is ImportMode.GOOD_ROWS:
            shop.chunk(applied, data)
        else:
            shop.atomic(applied, data)
        ended = _row(shop, applied, "status, file_claimed, error_code")
    assert ended == ("failed", False, "right_removed")


def test_f01_a_failure_report_needs_the_token_of_an_all_or_nothing_run(
    shop: Shop,
) -> None:
    from dotmac_imports.service import _fail_atomic_apply

    data = _file("R-1,1")
    with composed(shop.kind()):
        applied = shop.promoted(data, ImportMode.GOOD_ROWS)
        shop.chunk(applied, data, size=1)
        waiting = shop.promoted(_file("R-2,1"), ImportMode.GOOD_ROWS)
        _as_superuser(
            shop.url,
            "UPDATE mod_imports.import_runs SET status = 'running' WHERE id = :id",
            id=waiting,
        )
        for token in (None, uuid.uuid4()):
            with shop.tx() as db:
                assert not _fail_atomic_apply(
                    db, shop.caller, run_id=waiting, token=token, issue=GONE
                )
        assert _row(shop, waiting, "status") == ("running",)
    assert not hasattr(imports, "mark_failed")
    assert not hasattr(imports, "fail_atomic_apply")


# ── 2. what a check may leave ───────────────────────────────────────────────


@pytest.mark.parametrize("mode", list(ImportMode))
@pytest.mark.parametrize("hook", ("check", "exists", "identity", "check_file"))
def test_f02_a_trial_saves_nothing_a_kind_writes(
    shop: Shop, mode: ImportMode, hook: str
) -> None:
    seen: list[Any] = []

    def check(context: Any, record: Any) -> Any:
        seen.append(context)
        if hook == "check":
            _insert(context, "MADE-BY-A-TRIAL")
        return amount_check(context, record)

    def exists(context: Any, record: Any) -> bool:
        if hook == "exists":
            _insert(context, "MADE-BY-A-TRIAL")
        return False

    def identity(record: Any) -> str:
        if hook == "identity" and seen:
            _insert(seen[-1], "MADE-BY-A-TRIAL")
        return str(record.first["reference"])

    def check_file(context: Any, records: Any) -> Any:
        if hook == "check_file":
            _insert(context, "MADE-BY-A-TRIAL")
        return ()

    kind = shop.kind(
        check=check, exists=exists, identity=identity, check_file=check_file
    )
    with composed(kind):
        run_id, _ = shop.trial(_file("R-1,1"), mode)
        assert shop.run(run_id).status == RunStatus.DRY_RUN_READY
    assert shop.references() == []


@pytest.mark.parametrize("mode", list(ImportMode))
def test_f02_a_refused_record_leaves_no_write_of_its_check(
    shop: Shop, mode: ImportMode
) -> None:
    real: list[bool] = []

    def check(context: Any, record: Any) -> Any:
        reference = record.first["reference"]
        _insert(context, f"CHECK-{reference}")
        if real and reference == "R-1":
            return (ImportIssue("refused", "refused at the real import"),)
        return ()

    data = _file("R-1,1", "R-2,1")
    with composed(shop.kind(check=check)):
        applied = shop.promoted(data, mode)
        real.append(True)
        if mode is ImportMode.GOOD_ROWS:
            shop.chunk(applied, data)
        else:
            shop.atomic(applied, data)
    assert "CHECK-R-1" not in shop.references()


# ── 3. the guard ────────────────────────────────────────────────────────────


@pytest.mark.parametrize("how", ("connection", "sql", "rollback", "swallowed"))
def test_f03_a_commit_on_the_connection_saves_nothing(shop: Shop, how: str) -> None:
    data = _file("R-1,1", "R-2,1")

    def write(context: Any, record: Any) -> Any:
        result = shop.write(context, record)
        if record.first["reference"] == "R-2":
            if how == "connection":
                context.db.connection().commit()
            elif how == "sql":
                context.db.execute(text("/* done */ COMMIT"))
            elif how == "rollback":
                context.db.connection().rollback()
            else:
                with contextlib.suppress(Exception):
                    context.db.connection().exec_driver_sql("select 1; END")
        return result

    with composed(shop.kind(write=write)):
        applied = shop.promoted(data)
        with pytest.raises(WriterCommitted):
            shop.atomic(applied, data)
        run = shop.run(applied)
    assert (shop.effects(), run.status) == ((0, 0, 0, 0, 0), "failed")


def test_f03_a_trials_check_cannot_commit(shop: Shop) -> None:
    def check(context: Any, record: Any) -> Any:
        _insert(context, "COMMITTED-BY-A-TRIAL")
        context.db.connection().commit()
        return amount_check(context, record)

    with composed(shop.kind(check=check)):
        run_id, _ = shop.upload(_file("R-1,1"))
        with pytest.raises(WriterCommitted):
            shop.check(run_id, _file("R-1,1"))
    assert shop.references() == []


@pytest.mark.parametrize("mode", list(ImportMode))
def test_f03_a_commit_behind_the_engines_back_is_found(
    shop: Shop, mode: ImportMode
) -> None:
    """Straight on the driver, past every hook: the transaction id gives it away.
    What it committed stays committed."""

    def write(context: Any, record: Any) -> Any:
        context.db.connection().connection.cursor().execute("COMMIT")
        return {}

    data = _file("R-1,1")
    with composed(shop.kind(write=write)):
        applied = shop.promoted(data, mode)
        with pytest.raises(WriterCommitted):
            if mode is ImportMode.GOOD_ROWS:
                shop.chunk(applied, data)
            else:
                shop.atomic(applied, data)


# ── 4. one savepoint for the whole file ─────────────────────────────────────


def test_f04_all_or_nothing_takes_no_savepoint_per_record(shop: Shop) -> None:
    def count(rows: int) -> int:
        seen: list[str] = []

        def record(conn: Any, cursor: Any, statement: str, *_: Any) -> None:
            if statement.startswith("SAVEPOINT"):
                seen.append(statement)

        data = _file(*[f"S{rows}-{n},1" for n in range(rows)])
        applied = shop.promoted(data)
        event.listen(shop.engine, "before_cursor_execute", record)
        try:
            shop.atomic(applied, data)
        finally:
            event.remove(shop.engine, "before_cursor_execute", record)
        return len(seen)

    with composed(shop.kind(write=lambda context, record: {})):
        assert count(2) == count(20)


def test_f04_the_row_at_fault_is_named_for_an_unexpected_error(shop: Shop) -> None:
    data = _file("R-1,1", "R-2,1")

    def write(context: Any, record: Any) -> Any:
        if record.first["reference"] == "R-2":
            context.db.execute(text("SELECT 1/0"))
        return {}

    with composed(shop.kind(write=write)):
        applied = shop.promoted(data)
        with pytest.raises(DBAPIError):
            shop.atomic(applied, data)
        run = shop.run(applied)
    assert (run.error_code, run.error_row) == ("unexpected_error", 3)


# ── 5. locks ────────────────────────────────────────────────────────────────


def test_f05_locks_do_not_grow_with_the_file_and_come_in_order(shop: Shop) -> None:
    held: list[int] = []
    keys: list[int] = []

    def write(context: Any, record: Any) -> Any:
        if not held:
            held.append(
                context.db.execute(
                    text(
                        "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' "
                        "AND pid = pg_backend_pid()"
                    )
                ).scalar_one()
            )
        return {}

    def record(conn: Any, cursor: Any, statement: str, params: Any, *_: Any) -> None:
        if "pg_advisory_xact_lock" in statement:
            _, _, *kind_code, bucket = params["key"].split(":")
            keys.append((len(kind_code), int(bucket)))

    data = _file(*_numbered(600))

    def locks(context: Any, records: Any) -> list[str]:
        return [f"account-{n}" for record in records for n in record.row_numbers]

    shop.setting("all_or_nothing.max_rows", 600)
    with composed(shop.kind(write=write, locks=locks)):
        applied = shop.promoted(data)
        event.listen(shop.engine, "before_cursor_execute", record)
        shop.atomic(applied, data)
        event.remove(shop.engine, "before_cursor_execute", record)
    assert 256 < held[0] <= 512
    # Shared lock names first, then the kind's records, each in bucket order.
    assert keys == sorted(set(keys))


def _other_kind_import(shop: Any, data: bytes) -> uuid.UUID:
    source = SourceDocument(
        file_id=uuid.uuid4(), checksum_sha256=hashlib.sha256(data).hexdigest()
    )
    with shop.tx() as db:
        run = create_dry_run(
            db,
            shop.caller,
            kind=_OTHER,
            source=source,
            mapping=ColumnMapping((("amount", "Amount Paid"), ("reference", "Ref No"))),
        )
    shop.check(run.id, data)
    with shop.tx() as db:
        return promote(db, shop.caller, run_id=run.id, source=source).run.id


@pytest.mark.parametrize("shared_lock", (False, True))
def test_f05_kinds_wait_for_each_other_only_over_a_shared_lock_name(
    shop: Shop, shared_lock: bool
) -> None:
    """A large file of one kind, and a small one of another beside it."""
    data, other = _file(*_numbered(600)), _file(*_numbered(20))
    gate = Gate(shop)

    def locks(context: Any, records: Any) -> list[str]:
        return ["account"] if shared_lock else []

    def held(context: Any, record: Any) -> Any:
        gate.reached.set()
        assert gate.open.wait(timeout=60)
        return {}

    shop.setting("all_or_nothing.max_rows", 600)
    first = shop.kind(write=held, locks=locks)
    second = make_kind(_OTHER, write=lambda context, record: {}, locks=locks)
    with composed(first, second):
        one_run = shop.promoted(data)
        two_run = _other_kind_import(shop, other)
        one = _in_thread(lambda: shop.atomic(one_run, data))
        assert gate.reached.wait(timeout=60)
        two = _in_thread(lambda: shop.atomic(two_run, other))
        two[0].join(timeout=3 if shared_lock else 30)
        waited = two[0].is_alive()
        gate.open.set()
        assert _finish(*one).status == RunStatus.COMPLETED
        assert _finish(*two).status == RunStatus.COMPLETED
    assert waited is shared_lock


def test_f05_in_parts_a_record_is_locked_while_it_is_made(shop: Shop) -> None:
    left, right = _file("SHARED,1"), _file("SHARED,1", "P-1,1")
    gate = Gate(shop)
    with composed(shop.kind(write=gate.write)):
        first, one_files = _applied_parts(shop, left)
        second, two_files = _applied_parts(shop, right)
        one = _claim(shop, first, one_files)
        two = _claim(shop, second, two_files)

        def settle(prepared: Any) -> Any:
            with shop.tx() as db:
                return apply_claimed_partition(db, shop.caller, prepared)

        a = _in_thread(lambda: settle(one))
        assert gate.reached.wait(timeout=60)
        b = _in_thread(lambda: settle(two))
        b[0].join(timeout=2)
        waited = b[0].is_alive()
        gate.open.set()
        _finish(*a)
        _finish(*b)
    assert waited
    assert shop.references() == ["SHARED"]


# ── 6. cancelling a trial ───────────────────────────────────────────────────


@pytest.mark.parametrize("size", (200, 1))
def test_f06_a_trial_cancelled_while_it_is_checked_never_becomes_ready(
    shop: Shop, size: int
) -> None:
    data = _file("R-1,1", "R-2,1")
    reached, go_on = threading.Event(), threading.Event()

    def check(context: Any, record: Any) -> Any:
        if not reached.is_set():
            reached.set()
            assert go_on.wait(timeout=60)
        return ()

    def work(run_id: uuid.UUID) -> None:
        with shop.tx() as db:
            validate_next_chunk(
                db, shop.caller, run_id=run_id, data=data, chunk_size=size
            )

    with composed(shop.kind(check=check)):
        run_id, _ = shop.upload(data)
        worker = _in_thread(lambda: work(run_id))
        assert reached.wait(timeout=60)
        asking = _in_thread(lambda: shop.cancel(run_id))
        asking[0].join(timeout=1)  # it waits for the group being checked
        go_on.set()
        _finish(*worker)
        _finish(*asking)
        assert shop.run(run_id).status == RunStatus.CANCELLED


def test_f06_a_stored_request_stops_the_next_group_and_the_promotion(
    shop: Shop,
) -> None:
    data = _file("R-1,1")
    with composed(shop.kind()):
        unchecked, _ = shop.upload(data)
        _ask_directly(shop, unchecked)
        with shop.tx() as db:
            late = validate_next_chunk(db, shop.caller, run_id=unchecked, data=data)
        assert (late.status, late.processed) == (RunStatus.CANCELLED, 0)

        ready, source = shop.trial(data)
        _ask_directly(shop, ready)
        with pytest.raises(PromotionRefused), shop.tx() as db:
            promote(db, shop.caller, run_id=ready, source=source)


def test_f06_cancelling_a_trial_being_promoted_is_not_reported_as_done(
    shop: Shop,
) -> None:
    data = _file("R-1,1")
    with composed(shop.kind()):
        run_id, source = shop.trial(data)
        with shop.tx() as promoting:
            promote(promoting, shop.caller, run_id=run_id, source=source)
            # It passes the first look and waits; the look under the lock refuses.
            asking = _in_thread(lambda: shop.cancel(run_id))
            asking[0].join(timeout=2)
            assert asking[0].is_alive()
        with pytest.raises(CancelRefused):
            _finish(*asking)
        with pytest.raises(CancelRefused):
            shop.cancel(run_id)


def test_f06_a_trial_in_parts_cancelled_during_its_last_part(shop: Shop) -> None:
    reached, go_on = threading.Event(), threading.Event()

    def check(context: Any, record: Any) -> Any:
        reached.set()
        assert go_on.wait(timeout=60)
        return ()

    with composed(shop.kind(check=check)):
        run_id, _, stored = _parts(shop, _file("R-1,1"))
        prepared = _claim(shop, run_id, stored)

        def settle() -> None:
            with shop.tx() as db:
                validate_claimed_partition(db, shop.caller, prepared)

        worker = _in_thread(settle)
        assert reached.wait(timeout=60)
        shop.cancel(run_id)
        go_on.set()
        _finish(*worker)
        assert shop.run(run_id).status == RunStatus.CANCELLED


def test_f06_an_all_or_nothing_import_with_a_dead_worker_is_not_cancelled(
    shop: Shop,
) -> None:
    data = _file("R-1,1")
    with composed(shop.kind()):
        applied, work = _dead_atomic(shop, data)
        with pytest.raises(CancelRefused):
            shop.cancel(applied)
        assert _give_up(shop, applied, work)


# ── 7 and 8. claiming parts ─────────────────────────────────────────────────


def test_f07_a_claim_waits_for_whoever_holds_the_run(shop: Shop) -> None:
    with composed(shop.kind()):
        run_id, _, stored = _parts(shop, _file("R-1,1"))
        with _run_held(shop, run_id):
            claim = _in_thread(lambda: _claim(shop, run_id, stored))
            claim[0].join(timeout=2)
            waited = claim[0].is_alive()
        _finish(*claim)
    assert waited


def test_f07_an_old_run_in_parts_that_nobody_owns_is_ended(shop: Shop) -> None:
    with composed(shop.kind()):
        applied, stored = _applied_parts(shop, _file("R-1,1"))
        _as_superuser(
            shop.url,
            "UPDATE mod_imports.import_runs SET created_by = NULL WHERE id = :id",
            id=applied,
        )
        boss = shop.people.add(RIGHT, SEE_ALL_PERMISSION)
        with shop.tx() as db:
            assert claim_partition(db, boss, run_id=applied) is None
        assert _row(shop, applied, "status, error_code") == (
            "failed",
            "run_has_no_owner",
        )


def test_f08_a_worker_is_told_that_a_part_is_still_held(shop: Shop) -> None:
    data = _file("R-1,1", "R-2,1")
    with composed(shop.kind()):
        run_id, _, stored = _parts(shop, data)
        first = _claim(shop, run_id, stored)
        second = _claim(shop, run_id, stored)
        with shop.tx() as db:
            validate_claimed_partition(db, shop.caller, second)
        with pytest.raises(imports.PartitionHeld) as held:
            _claim(shop, run_id, stored)
        assert held.value.until > datetime.now(UTC)
        with shop.tx() as db:
            again = claim_partition(
                db,
                shop.caller,
                run_id=run_id,
                now=held.value.until + timedelta(seconds=1),
            )
        assert again is not None and again.ordinal == first.claim.ordinal


def test_f08_an_expired_or_ended_claim_settles_nothing(shop: Shop) -> None:
    data = _file("R-1,1")
    with composed(shop.kind()):
        applied, stored = _applied_parts(shop, data)
        late = _claim(shop, applied, stored)
        with pytest.raises(PartitionClaimLost), shop.tx() as db:
            apply_claimed_partition(
                db,
                shop.caller,
                late,
                now=datetime.now(UTC) + timedelta(days=1),
            )
        work = uuid.uuid4()
        with shop.tx() as db:
            imports.assign_work(db, shop.caller, run_id=applied, work_id=work)
        assert _give_up(shop, applied, work)
        with pytest.raises(PartitionClaimLost), shop.tx() as db:
            apply_claimed_partition(db, shop.caller, late)
    assert shop.references() == []


# ── 9. the same record in two parts ─────────────────────────────────────────


@pytest.mark.parametrize(
    "rows",
    (("SAME,1", "SAME,2"), ("SAME,x", "SAME,2", "SAME,3"), ("SAME,1", "SAME,x")),
)
def test_f09_parts_find_a_repeated_record_like_one_file_does(
    shop: Shop, rows: tuple[str, ...]
) -> None:
    data = _file(*rows)
    with composed(shop.kind()):
        whole, _ = shop.trial(data, ImportMode.GOOD_ROWS)
        run_id, source, stored = _parts(shop, data)
        # Settled last part first: the lowest row still wins.
        claims = [_claim(shop, run_id, stored) for _ in rows]
        for prepared in reversed(claims):
            with shop.tx() as db:
                validate_claimed_partition(db, shop.caller, prepared)
        assert shop.outcomes(run_id) == shop.outcomes(whole)
        parted, single = shop.run(run_id), shop.run(whole)
        assert (parted.ok_rows, parted.failed_rows, parted.skipped_rows) == (
            single.ok_rows,
            single.failed_rows,
            single.skipped_rows,
        )
        with shop.tx() as db:
            applied = promote(db, shop.caller, run_id=run_id, source=source).run.id
        claims = [_claim(shop, applied, stored) for _ in rows]
        for prepared in reversed(claims):  # the writer runs last part first
            with shop.tx() as db:
                apply_claimed_partition(db, shop.caller, prepared)
        assert shop.outcomes(applied) == shop.outcomes(whole)


def test_f09_one_file_refuses_a_repeat_and_an_uncertain_record(shop: Shop) -> None:
    def identity(record: Any) -> str | None:
        return None if record.first["reference"] == "U" else record.first["reference"]

    with composed(shop.kind(identity=identity)):
        run_id, _ = shop.trial(_file("R,1", "R,2", "U,1"), ImportMode.GOOD_ROWS)
        assert [code for _, _, code in shop.outcomes(run_id)] == [
            None,
            "record_repeated_in_file",
            "record_identity_uncertain",
        ]


# ── 10. a lost connection ───────────────────────────────────────────────────


def test_f10_a_lost_connection_may_be_tried_again(shop: Shop) -> None:
    data = _file("R-1,1")
    seen: list[int] = []

    def write(context: Any, record: Any) -> Any:
        if not seen:
            pid = context.db.execute(text("SELECT pg_backend_pid()")).scalar_one()
            seen.append(pid)
            admin = create_engine(_superuser_url())
            with admin.begin() as conn:
                conn.execute(text("SELECT pg_terminate_backend(:p)"), {"p": pid})
            admin.dispose()
            time.sleep(0.3)
        return shop.write(context, record)

    with composed(shop.kind(write=write)):
        applied = shop.promoted(data)
        with pytest.raises(DBAPIError):
            shop.atomic(applied, data)
        assert shop.run(applied).status == RunStatus.RUNNING
        assert shop.atomic(applied, data).status == RunStatus.COMPLETED


# ── 12. settlement uses the stored part ─────────────────────────────────────


@pytest.mark.parametrize(
    "change",
    (
        {"start_row": 5},
        {"row_count": 9},
        {"file_id": uuid.UUID(int=1)},
        {"checksum_sha256": "a" * 64},
        "rows",
    ),
)
def test_f12_a_claim_that_differs_from_its_part_settles_nothing(
    shop: Shop, change: Any
) -> None:
    with composed(shop.kind()):
        applied, stored = _applied_parts(shop, _file("R-1,1"))
        prepared = _claim(shop, applied, stored)
        altered = (
            dataclasses.replace(prepared, rows=prepared.rows * 2)
            if change == "rows"
            else dataclasses.replace(
                prepared, claim=dataclasses.replace(prepared.claim, **change)
            )
        )
        with pytest.raises(SourceMismatch), shop.tx() as db:
            apply_claimed_partition(db, shop.caller, altered)
    assert shop.references() == []


# ── 13. isolation ───────────────────────────────────────────────────────────


def test_f13_locks_are_refused_outside_read_committed(shop: Shop) -> None:
    data = _file("R-1,1")

    @contextmanager
    def repeatable() -> Iterator[Session]:
        with Session(shop.engine, expire_on_commit=False) as db, db.begin():
            db.connection(execution_options={"isolation_level": "REPEATABLE READ"})
            yield db

    with composed(shop.kind()):
        applied = shop.promoted(data)
        with pytest.raises(ResourceUnavailableError, match="read committed"):
            run_atomic_apply(repeatable, shop.caller, run_id=applied, data=data)
    assert shop.references() == []


# ── 14. the warning ─────────────────────────────────────────────────────────


@pytest.mark.parametrize("ending", ("cancelled", "failed"))
def test_f14_an_ended_import_that_saved_records_is_warned_about(
    shop: Shop, ending: str
) -> None:
    data = _file("R-1,1", "R-2,1")
    with composed(shop.kind()):
        applied = shop.promoted(data, ImportMode.GOOD_ROWS)
        work = uuid.uuid4() if hasattr(imports, "assign_work") else None
        shop.chunk(applied, data, size=1)
        if ending == "cancelled":
            shop.cancel(applied)
        else:
            with shop.tx() as db:
                imports.assign_work(db, shop.caller, run_id=applied, work_id=work)
            _give_up(shop, applied, work)
        again, source = shop.trial(data, ImportMode.GOOD_ROWS)
        with shop.tx() as db:
            earlier = promote(db, shop.caller, run_id=again, source=source).earlier
    assert [item.run_id for item in earlier] == [applied]


# ── breaks nobody noticed ───────────────────────────────────────────────────


def test_b_a_record_saved_in_part_ends_the_run(shop: Shop) -> None:
    data = _file("A,1", "A,2", "B,1")
    with composed(shop.kind(record_key=("reference",))):
        applied = shop.promoted(data, ImportMode.GOOD_ROWS)
        shop.chunk(applied, data, size=1)
        _as_superuser(
            shop.url,
            "DELETE FROM mod_imports.import_run_rows WHERE run_id = :id "
            "AND row_number = 2",
            "UPDATE mod_imports.import_runs SET total_rows = 1, ok_rows = 1 "
            "WHERE id = :id",
            id=applied,
        )
        progress = shop.chunk(applied, data, size=1)
    assert progress.status == RunStatus.FAILED
    assert shop.references() == ["A", "A"]


@pytest.mark.parametrize("mode", list(ImportMode))
def test_b_the_whole_file_is_checked_again_at_the_real_import(
    shop: Shop, mode: ImportMode
) -> None:
    def unbalanced(context: Any, records: Any) -> Any:
        return (ImportIssue("not_balanced", "does not balance"),)

    data = _file("R-1,1")
    with composed(shop.kind()):
        applied = shop.promoted(data, mode)
    with composed(shop.kind(check_file=unbalanced)):
        if mode is ImportMode.GOOD_ROWS:
            shop.chunk(applied, data)
        else:
            shop.atomic(applied, data)
        assert shop.run(applied).error_code == "not_balanced"
    assert shop.references() == []


def test_b_records_with_their_own_number_go_first(shop: Shop) -> None:
    order: list[str] = []

    def write(context: Any, record: Any) -> Any:
        order.append(record.first["reference"])
        return {}

    data = _file("NEW-1,1", "OWN-1,1")
    kind = shop.kind(
        write=write,
        has_own_number=lambda record: record.first["reference"].startswith("OWN"),
    )
    with composed(kind):
        for mode in ImportMode:
            order.clear()
            body = data if mode is ImportMode.ALL_OR_NOTHING else data + b"X,1,\n"
            applied = shop.promoted(body, mode)
            if mode is ImportMode.ALL_OR_NOTHING:
                shop.atomic(applied, body)
            else:
                shop.chunk(applied, body)
            assert order[0] == "OWN-1"


def test_b_the_row_limit_holds_at_promotion_and_not_after(shop: Shop) -> None:
    from dotmac_imports import service

    data = _file("R-1,1", "R-2,1")
    real = service._row_limit
    with composed(shop.kind()):
        run_id, source = shop.trial(data)
        service._row_limit = lambda db, run: 1
        try:
            with pytest.raises(ImportsError, match="limit"), shop.tx() as db:
                promote(db, shop.caller, run_id=run_id, source=source)
            service._row_limit = real
            with shop.tx() as db:
                applied = promote(db, shop.caller, run_id=run_id, source=source).run.id
            service._row_limit = lambda db, run: 1
            assert shop.atomic(applied, data).status == RunStatus.COMPLETED
        finally:
            service._row_limit = real
    assert shop.references() == ["R-1", "R-2"]


def test_b_an_old_run_claims_its_file_when_it_goes_on(shop: Shop) -> None:
    data = _file("R-1,1", "R-2,1")
    with composed(shop.kind()):
        old = shop.promoted(data, ImportMode.GOOD_ROWS)
        _as_superuser(
            shop.url,
            "UPDATE mod_imports.import_runs SET file_claimed = false WHERE id = :id",
            id=old,
        )
        shop.chunk(old, data, size=1)
        again, source = shop.trial(data, ImportMode.GOOD_ROWS)
        with pytest.raises(FileBeingApplied), shop.tx() as db:
            promote(db, shop.caller, run_id=again, source=source)


def test_b_a_read_only_person_may_read_and_not_change(shop: Shop) -> None:
    data = _file("R-1,1")
    with composed(shop.kind()):
        run_id, source = shop.trial(data)

        def resolve(db: Any, tenant: uuid.UUID, person: uuid.UUID) -> Any:
            found = shop.people.resolve(db, tenant, person)
            return found and dataclasses.replace(found, read_only=True)

        reader = dataclasses.replace(shop.caller, people=resolve)
        with shop.tx() as db:
            get_run(db, reader, run_id=run_id)
        with pytest.raises(ImportRefused, match="person_refused"), shop.tx() as db:
            promote(db, reader, run_id=run_id, source=source)


@pytest.mark.parametrize("wrong", ("person", "tenant"))
def test_b_an_answer_for_somebody_else_is_refused(shop: Shop, wrong: str) -> None:
    with composed(shop.kind()):
        run_id, _ = shop.upload(_file("R-1,1"))

        def resolve(db: Any, tenant: uuid.UUID, person: uuid.UUID) -> Any:
            return SignedInPerson(
                id=uuid.uuid4() if wrong == "person" else person,
                tenant_id=uuid.uuid4() if wrong == "tenant" else tenant,
                display_name="Somebody",
                email=None,
                audience="staff",
                permissions=frozenset({RIGHT, SEE_ALL_PERMISSION}),
            )

        liar = dataclasses.replace(shop.caller, people=resolve)
        with pytest.raises(ImportRefused, match="person_refused"), shop.tx() as db:
            get_run(db, liar, run_id=run_id)


def test_b_a_field_right_is_needed_on_an_existing_run(shop: Shop) -> None:
    with composed(shop.kind(fields=fields(price_right=PRICE_RIGHT))):
        shop.people.rights[shop.caller.person_id] = {RIGHT, PRICE_RIGHT}
        run_id, _ = shop.upload(_file("R-1,1"))
        other = shop.people.add(RIGHT, SEE_ALL_PERMISSION)
        with pytest.raises(ImportRefused, match="right_missing"), shop.tx() as db:
            get_run(db, other, run_id=run_id)


@pytest.mark.parametrize("state", ("40001", "40P01"))
def test_b_a_retry_starts_the_whole_file_again(shop: Shop, state: str) -> None:
    calls: list[str] = []

    def write(context: Any, record: Any) -> Any:
        result = shop.write(context, record)
        calls.append(record.first["reference"])
        if calls == ["R-1", "R-2", "R-3"]:
            context.db.execute(
                text(f"DO $$ BEGIN RAISE EXCEPTION USING ERRCODE = '{state}'; END $$")
            )
        return result

    data = _file("R-1,1", "R-2,1", "R-3,1")
    with composed(shop.kind(write=write)):
        applied = shop.promoted(data)
        assert shop.atomic(applied, data).ok == 3
    assert calls == ["R-1", "R-2", "R-3"] * 2
    assert shop.effects()[:3] == (3, 3, 3)


def test_b_two_people_promoting_one_trial_make_one_import(shop: Shop) -> None:
    data = _file("R-1,1")
    with composed(shop.kind()):
        run_id, source = shop.trial(data)
        boss = shop.people.add(RIGHT, SEE_ALL_PERMISSION)
        barrier = threading.Barrier(2)

        def go(caller: Any) -> uuid.UUID:
            with shop.tx() as db:
                barrier.wait(timeout=30)
                return promote(db, caller, run_id=run_id, source=source).run.id

        workers = [
            _in_thread(lambda: go(shop.caller)),
            _in_thread(lambda: go(boss)),
        ]
        for thread, _ in workers:
            thread.join(timeout=60)
        made = {r["value"] for _, r in workers if "value" in r}
    assert len(made) == 1
    assert (
        shop.scalar("SELECT count(*) FROM mod_imports.import_runs WHERE NOT dry_run")
        == 1
    )


def test_b_the_mode_left_out_is_all_or_nothing(shop: Shop) -> None:
    data = _file("R-1,1")
    source = SourceDocument(
        file_id=uuid.uuid4(), checksum_sha256=hashlib.sha256(data).hexdigest()
    )
    with composed(shop.kind()), shop.tx() as db:
        run = create_dry_run(
            db,
            shop.caller,
            kind=KIND,
            source=source,
            mapping=ColumnMapping((("amount", "Amount Paid"), ("reference", "Ref No"))),
        )
        assert run.mode == ImportMode.ALL_OR_NOTHING


def test_b_the_old_worker_is_stopped_by_its_token(shop: Shop) -> None:
    data = _file("R-1,1")
    with composed(shop.kind()):
        applied = shop.promoted(data)
        with shop.tx() as db:
            _, old = start_atomic_apply(db, shop.caller, run_id=applied)
        with shop.tx() as db:
            start_atomic_apply(db, shop.caller, run_id=applied)
        with pytest.raises(RunTakenOver), shop.tx() as db:
            apply_atomic(db, shop.caller, run_id=applied, data=data, token=old)


# ── 11. migration, down and up again ────────────────────────────────────────


def _downgrade(admin_url: str, target: str = "im_0001_import_runs") -> None:
    from alembic import command
    from alembic.config import Config

    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO_ROOT / "alembic"))
    cfg.set_main_option(
        "version_locations",
        f"{KERNEL_VERSIONS} {ASSEMBLY_VERSIONS} {IMPORTS_VERSIONS} "
        f"{NUMBERING_VERSIONS}",
    )
    cfg.attributes["module_plane_selections"] = (
        ModulePlaneSelection(
            module="numbering", planes=(ModulePlane.TENANT, ModulePlane.PLATFORM)
        ),
    )
    before = os.environ.get("MIGRATION_DATABASE_URL")
    os.environ["MIGRATION_DATABASE_URL"] = admin_url
    try:
        command.downgrade(cfg, target)
    finally:
        if before is not None:
            os.environ["MIGRATION_DATABASE_URL"] = before


def _query(url: str, statement: str) -> list[tuple[Any, ...]]:
    engine = create_engine(_url_for(_superuser_url(), url.rpartition("/")[2]))
    try:
        with engine.connect() as conn:
            return [tuple(row) for row in conn.execute(text(statement))]
    finally:
        engine.dispose()


_FORCED = (
    "SELECT relname, relrowsecurity, relforcerowsecurity FROM pg_class c "
    "JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'mod_imports' "
    "AND relkind = 'r' ORDER BY relname"
)


def _old_versions(tmp_path: Path) -> Path:
    old = tmp_path / "im_0001"
    old.mkdir()
    shutil.copy(IMPORTS_VERSIONS / "im_0001_import_runs.py", old)
    return old


def test_f11_two_tenants_legacy_states_go_up_down_and_up(tmp_path: Path) -> None:
    data = _legacy_data()
    with _scratch() as urls:
        _upgrade(urls[0], _old_versions(tmp_path))
        expected: dict[uuid.UUID, str] = {}
        for legacy in (Legacy(urls[0]), Legacy(urls[0])):
            trial = legacy.run(data, status="dry_run_ready", dry_run=True)
            expected[trial] = "all_or_nothing"
            waiting = legacy.run(data, status="pending", dry_run=True)
            expected[waiting] = "all_or_nothing"
            done = legacy.run(
                data, status="completed", dry_run=False, saved=(1, 2), source=trial
            )
            other = legacy.run(data, status="dry_run_ready", dry_run=True)
            expected[other] = "all_or_nothing"
            failed = legacy.run(data, status="failed", dry_run=False, source=other)
            expected[done] = expected[failed] = "good_rows"

        def modes() -> dict[uuid.UUID, str]:
            found = dict(
                _query(urls[0], "SELECT id, mode FROM mod_imports.import_runs")
            )
            return {key: found[key] for key in expected}

        _upgrade(urls[0], IMPORTS_VERSIONS)
        assert modes() == expected
        assert all(row[1] and row[2] for row in _query(urls[0], _FORCED))
        _downgrade(urls[0])
        left = _query(urls[0], _FORCED)
        assert len(left) == 3 and all(row[1] and row[2] for row in left)
        _upgrade(urls[0], IMPORTS_VERSIONS)
        assert modes() == expected


_SET = "UPDATE mod_imports.import_runs SET "
_SET_CANCELLED = _SET + "status = 'cancelled' WHERE id = :id"
_SET_RUNNING = _SET + "dry_run = false, status = 'running' WHERE id = :id"
_SET_PENDING = _SET + "dry_run = false, status = 'pending' WHERE id = :id"


@pytest.mark.parametrize(
    ("change", "refusal"),
    (
        (_SET_CANCELLED, "cannot read"),
        (_SET_RUNNING, "all-or-nothing import is unfinished"),
        (_SET_PENDING, "all-or-nothing import is unfinished"),
        (None, "cancel request"),
    ),
)
def test_f11_the_downgrade_refuses_what_old_code_would_get_wrong(
    tmp_path: Path, change: str | None, refusal: str
) -> None:
    with _scratch() as urls:
        _upgrade(urls[0], _old_versions(tmp_path))
        legacy = Legacy(urls[0])
        run = legacy.run(_legacy_data(), status="pending", dry_run=True)
        _upgrade(urls[0], IMPORTS_VERSIONS)
        if change is None:
            _as_superuser(
                urls[0],
                "INSERT INTO mod_imports.import_cancel_requests (id, tenant_id, "
                "run_id, requested_by) VALUES (gen_random_uuid(), :t, :id, 'x')",
                t=legacy.tenant_id,
                id=run,
            )
        else:
            _as_superuser(
                urls[0],
                change,
                id=run,
            )
        with pytest.raises(ProgrammingError, match=refusal):
            _downgrade(urls[0])
        assert all(row[1] and row[2] for row in _query(urls[0], _FORCED))


def test_b_a_stored_request_stops_a_good_rows_import_before_its_next_group(
    shop: Shop,
) -> None:
    data = _file("R-1,1", "R-2,1")
    with composed(shop.kind()):
        applied = shop.promoted(data, ImportMode.GOOD_ROWS)
        shop.chunk(applied, data, size=1)
        with _run_held(shop, applied):
            shop.cancel(applied)
        assert shop.chunk(applied, data, size=1).status == RunStatus.CANCELLED
    assert shop.references() == ["R-1"]


def test_b_a_part_finishing_on_a_run_given_up_meanwhile_saves_nothing(
    shop: Shop,
) -> None:
    gate = Gate(shop)
    with composed(shop.kind(write=gate.write)):
        applied, stored = _applied_parts(shop, _file("R-1,1"))
        work = uuid.uuid4()
        with shop.tx() as db:
            imports.assign_work(db, shop.caller, run_id=applied, work_id=work)
        prepared = _claim(shop, applied, stored)

        def settle() -> None:
            with shop.tx() as db:
                apply_claimed_partition(db, shop.caller, prepared)

        worker = _in_thread(settle)
        assert gate.reached.wait(timeout=60)
        assert _finish(*_in_thread(lambda: _give_up(shop, applied, work)))
        gate.open.set()
        with pytest.raises(PartitionClaimLost):
            _finish(*worker)
        assert _row(shop, applied, "status, total_rows") == ("failed", 0)
    assert shop.references() == []


# ── second review ───────────────────────────────────────────────────────────


def _refused_by_the_database(context: Any, record: Any) -> Any:
    """An owner's writer that turns a unique rule's refusal into its own."""
    statement = text("INSERT INTO widgets.accounts (tenant_id, code) VALUES (:t, :c)")
    values = {"t": context.tenant_id, "c": record.first["reference"]}
    try:
        context.db.execute(statement, values)
        if record.first["reference"] == "R-2":
            context.db.execute(statement, values)
    except IntegrityError:
        raise RowRejected("taken", "the code is taken", field="reference") from None
    return {}


@pytest.mark.parametrize("mode", list(ImportMode))
def test_f15_a_refusal_after_a_database_error_stays_a_refusal(
    shop: Shop, mode: ImportMode
) -> None:
    data = _file("R-1,1", "R-2,1", "R-3,1")
    with composed(shop.kind(write=_refused_by_the_database)):
        applied = shop.promoted(data, mode)
        if mode is ImportMode.GOOD_ROWS:
            assert shop.chunk(applied, data).status == RunStatus.COMPLETED_WITH_ERRORS
            assert shop.outcomes(applied)[1] == (2, "error", "taken")
        else:
            assert shop.atomic(applied, data).status == RunStatus.FAILED
            run = shop.run(applied)
            assert (run.error_code, run.error_row) == ("taken", 3)


@pytest.mark.parametrize("parts", (False, True))
def test_f16_nothing_of_a_refused_record_runs_outside_its_savepoint(
    shop: Shop, parts: bool
) -> None:
    """`identity` writing through a session its check was given."""
    contexts: list[Any] = []
    real: list[bool] = []

    def check(context: Any, record: Any) -> Any:
        contexts[:] = [context]
        return (ImportIssue("refused", "no"),) if real else ()

    def identity(record: Any) -> str:
        if real and contexts:
            _insert(contexts[0], "BY-IDENTITY")
        return str(record.first["reference"])

    data = _file("R-1,1")
    with composed(shop.kind(check=check, identity=identity)):
        if parts:
            applied, stored = _applied_parts(shop, data)
            real.append(True)
            _settle(shop, applied, stored, apply_claimed_partition)
        else:
            applied = shop.promoted(data, ImportMode.GOOD_ROWS)
            real.append(True)
            shop.chunk(applied, data)
    assert shop.references() == []


def test_f17_a_trial_asked_to_stop_at_the_last_moment_is_not_ready(
    shop: Shop,
) -> None:
    data = _file("R-1,1")
    with composed(shop.kind()):
        run_id, _ = shop.upload(data)
        with shop.tx() as db:  # everything checked, not yet committed
            validate_next_chunk(db, shop.caller, run_id=run_id, data=data)
            asking = _in_thread(lambda: shop.cancel(run_id))
            asking[0].join(timeout=2)
        _finish(*asking)
        assert shop.run(run_id).status == RunStatus.CANCELLED


@pytest.mark.parametrize("parts", (False, True))
def test_f18_what_the_trial_refused_stays_left_out(shop: Shop, parts: bool) -> None:
    looked: list[str] = []
    fixed: list[bool] = []

    def check(context: Any, record: Any) -> Any:
        reference = record.first["reference"]
        looked.append(reference)
        if reference == "R-2" and not fixed:
            return (ImportIssue("no_account", "no such account", field="reference"),)
        return ()

    data = _file("R-1,1", "R-2,1")
    with composed(shop.kind(check=check)):
        if parts:
            run_id, source, stored = _parts(shop, data)
            _settle(shop, run_id, stored, validate_claimed_partition)
        else:
            run_id, source = shop.trial(data, ImportMode.GOOD_ROWS)
        with shop.tx() as db:
            applied = promote(db, shop.caller, run_id=run_id, source=source).run.id
        fixed.append(True)  # the account appears between the review and the import
        looked.clear()
        if parts:
            _settle(shop, applied, stored, apply_claimed_partition)
        else:
            shop.chunk(applied, data)
        assert shop.outcomes(applied) == shop.outcomes(run_id)
    assert (looked, shop.references()) == (["R-1"], ["R-1"])


@pytest.mark.parametrize("parts", (False, True))
def test_f23_nothing_is_locked_for_a_record_the_trial_refused(
    shop: Shop, parts: bool
) -> None:
    """Its account is not there, and a lock that makes one would leave it."""

    def check(context: Any, record: Any) -> Any:
        if record.first["reference"] == "R-2":
            return (ImportIssue("no_account", "no such account"),)
        return ()

    data = _file("R-1,1", "R-2,2")
    kind = shop.kind(
        check=check, locks=engine._account_locks, acquire=engine._touch_account
    )
    with composed(kind):
        if parts:
            run_id, source, stored = _parts(shop, data, rows=2)
            _settle(shop, run_id, stored, validate_claimed_partition)
            with shop.tx() as db:
                applied = promote(db, shop.caller, run_id=run_id, source=source).run.id
            _settle(shop, applied, stored, apply_claimed_partition)
        else:
            applied = shop.promoted(data, ImportMode.GOOD_ROWS)
            shop.chunk(applied, data)
    assert shop.references() == ["R-1"]
    with shop.tx() as db:
        codes = db.scalars(text("SELECT code FROM widgets.accounts")).all()
    assert codes == ["A1"]


def test_f19_settlement_keeps_the_first_reason_for_ending(shop: Shop) -> None:
    """The job is given up after settlement read the run and before it ends it,
    and has not committed yet: only reading under the lock sees it."""
    with composed(shop.kind()):
        applied, stored = _applied_parts(shop, _file("R-1,1"))
        work = uuid.uuid4()
        with shop.tx() as db:
            imports.assign_work(db, shop.caller, run_id=applied, work_id=work)
        prepared = _claim(shop, applied, stored)
        starter = shop.caller.person_id
        boss = shop.people.add(RIGHT, SEE_ALL_PERMISSION)
        shop.people.rights[starter] = set()
        given: list[bool] = []

        ended = threading.Event()
        jobs: list[Any] = []

        def give_up_slowly() -> None:
            with shop.tx() as db:
                given.append(
                    imports.give_up_run(
                        db,
                        tenant_id=shop.tenant_id,
                        run_id=applied,
                        work_id=work,
                        reason=GONE,
                    )
                )
                ended.set()
                time.sleep(1.5)  # not committed while settlement reads the run

        def resolve(db: Any, tenant: uuid.UUID, person: uuid.UUID) -> Any:
            if person == starter and not jobs:
                jobs.append(_in_thread(give_up_slowly))
                assert ended.wait(timeout=60)
            return shop.people.resolve(db, tenant, person)

        with pytest.raises(PartitionClaimLost), shop.tx() as db:
            apply_claimed_partition(
                db, dataclasses.replace(boss, people=resolve), prepared
            )
        _finish(*jobs[0])
        assert given == [True]
        shop.people.rights[starter] = {RIGHT}
        assert _row(shop, applied, "status, error_code") == ("failed", "gave_up")


def test_f19_a_right_taken_away_before_a_part_is_settled_ends_the_run(
    shop: Shop,
) -> None:
    with composed(shop.kind()):
        applied, stored = _applied_parts(shop, _file("R-1,1"))
        prepared = _claim(shop, applied, stored)
        shop.people.rights[shop.caller.person_id] = set()
        with shop.tx() as db:
            apply_claimed_partition(db, shop.caller, prepared)
        assert _row(shop, applied, "status, error_code") == ("failed", "right_removed")
    assert shop.references() == []


@pytest.mark.parametrize("person", ("starter", "lapsed"))
def test_f20_somebody_looking_read_only_cannot_end_the_import(
    shop: Shop, person: str
) -> None:
    data = _file("R-1,1")

    def resolve(db: Any, tenant: uuid.UUID, who: uuid.UUID) -> Any:
        found = shop.people.resolve(db, tenant, who)
        return found and dataclasses.replace(found, read_only=True)

    with composed(shop.kind()):
        run_id, _ = shop.upload(data)
        if person == "lapsed":
            shop.people.rights[shop.caller.person_id] = set()
        viewer = dataclasses.replace(shop.caller, people=resolve)
        with pytest.raises(ImportRefused, match="person_refused"), shop.tx() as db:
            validate_next_chunk(db, viewer, run_id=run_id, data=data)
        assert _row(shop, run_id, "status") == ("pending",)


def test_f21_a_part_saved_past_its_lease_is_still_unfinished(shop: Shop) -> None:
    gate = Gate(shop)
    with composed(shop.kind(write=gate.write)):
        applied, stored = _applied_parts(shop, _file("R-1,1"))
        prepared = _claim(shop, applied, stored)

        def settle() -> None:
            with shop.tx() as db:
                apply_claimed_partition(db, shop.caller, prepared)

        worker = _in_thread(settle)
        assert gate.reached.wait(timeout=60)
        later = datetime.now(UTC) + timedelta(minutes=10)
        with pytest.raises(imports.PartitionHeld) as held, shop.tx() as db:
            claim_partition(db, shop.caller, run_id=applied, now=later)
        assert later < held.value.until < later + timedelta(minutes=1)
        gate.open.set()
        _finish(*worker)


@pytest.mark.parametrize(
    ("statement", "ends"),
    (
        ("SELECT E'it\\'s; commit now'", False),
        ("SELECT e'a\\\\'; COMMIT", True),
        ("SELECT E'\\''; COMMIT; --'", True),
        ("SELECT 'a\\'; COMMIT", True),
    ),
)
def test_f22_escape_strings_are_read_as_postgres_reads_them(
    statement: str, ends: bool
) -> None:
    from dotmac_imports.records import ends_transaction

    assert ends_transaction(statement) is ends


def test_f11_an_old_trial_with_saved_outcomes_goes_on(
    tmp_path: Path,
) -> None:
    """A half-checked trial in parts from im_0001: good rows, outcomes kept."""
    with _scratch() as urls:
        _upgrade(urls[0], _old_versions(tmp_path))
        legacy = Legacy(urls[0])
        trial = legacy.run(_legacy_data(), status="running", dry_run=True, saved=(1, 2))
        legacy.partitions(trial, ("completed", "pending"))
        _upgrade(urls[0], IMPORTS_VERSIONS)
        assert _query(urls[0], "SELECT mode FROM mod_imports.import_runs") == [
            ("good_rows",)
        ]
        assert _query(
            urls[0],
            "SELECT count(*) FROM mod_imports.import_run_rows "
            "WHERE identity_sha256 IS NULL AND status = 'ok'",
        ) == [(2,)]
