"""What a run remembers (unused headings, spreadsheet rows) and the row limits.

On PostgreSQL, with the made-up kind of `tests/test_imports_engine_pg.py`.
"""

from __future__ import annotations

import dataclasses
import hashlib
import io
import shutil
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
from dotmac_imports import (
    ColumnMapping,
    ImportIssue,
    ImportMode,
    ImportPartition,
    ImportRecord,
    ImportRun,
    ImportRunNotFound,
    KindContext,
    MalformedSource,
    PartitionDescriptor,
    PartitionPlanInvalid,
    PromotionRefused,
    RowRejected,
    RunStatus,
    SourceDocument,
    apply_claimed_partition,
    claim_partition,
    create_dry_run,
    decode,
    get_run,
    get_run_outcomes,
    iter_csv_partitions,
    promote,
    read_claimed_partition,
    register_partition_plan,
    validate_claimed_partition,
    validate_next_chunk,
)
from dotmac_kernel.settings_models import DomainSetting
from sqlalchemy import select, text
from sqlalchemy.exc import ProgrammingError

from tests import test_imports_engine_pg as engine
from tests.imports_kit import RIGHT, amount_check, composed
from tests.test_imports_engine_pg import (
    IMPORTS_VERSIONS,
    KIND,
    Legacy,
    Shop,
    _as_superuser,
    _file,
    _numbered,
    _scratch,
    _upgrade,
)
from tests.test_imports_fixes_pg import _FORCED, _query

database, shop = engine.database, engine.shop  # the same fixtures

MAPPING = ColumnMapping((("amount", "Amount Paid"), ("reference", "Ref No")))

# Spreadsheet rows: 1 heading, 2 and 3 empty, 4 holds a line break, 5, 6 empty, 7.
GAPPED = (
    b"Ref No,Amount Paid,note\n"
    b"\n"
    b",,\n"
    b'R-1,1,"two\nlines"\n'
    b"R-2,2,\n"
    b"\n"
    b"R-3,3,\n"
)


def _source_rows(shop: Shop, run_id: uuid.UUID) -> list[tuple[int, int | None]]:
    with shop.tx() as db:
        return [
            (item.row_number, item.source_row)
            for item in get_run_outcomes(db, shop.caller, run_id=run_id)
        ]


def _plan(
    shop: Shop,
    data: bytes,
    rows: int,
    numbers: bool = True,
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
                part.source_rows if numbers else None,
            )
        )
    with shop.tx() as db:
        run = create_dry_run(
            db,
            shop.caller,
            kind=KIND,
            source=source,
            mapping=MAPPING,
            mode=ImportMode.GOOD_ROWS,
        )
        register_partition_plan(
            db, shop.caller, run_id=run.id, source=source, descriptors=plan
        )
    return run.id, source, stored


def _settle(shop: Shop, run_id: uuid.UUID, stored: Any, settle: Any) -> None:
    while True:
        with shop.tx() as db:
            claim = claim_partition(db, shop.caller, run_id=run_id)
        if claim is None:
            return
        prepared = read_claimed_partition(
            claim, open_partition=lambda f: io.BytesIO(stored[f])
        )
        with shop.tx() as db:
            settle(db, shop.caller, prepared)


# ── unused headings ─────────────────────────────────────────────────────────


@pytest.mark.parametrize("mode", list(ImportMode))
def test_the_headings_no_field_takes_are_kept(shop: Shop, mode: ImportMode) -> None:
    data = b"Ref No,Colour,Amount Paid,Shoe size\nR-1,red,1,42\n"
    with composed(shop.kind()):
        applied = shop.promoted(data, mode)
        if mode is ImportMode.ALL_OR_NOTHING:
            shop.atomic(applied, data)
        else:
            shop.chunk(applied, data)
        run = shop.run(applied)
        assert run.status == RunStatus.COMPLETED
        assert run.unused_columns == ["Colour", "Shoe size"]
        assert shop.run(run.source_run_id).unused_columns == ["Colour", "Shoe size"]


def test_no_unused_heading_is_an_empty_list_and_an_unread_run_has_none(
    shop: Shop,
) -> None:
    with composed(shop.kind()):
        waiting, _ = shop.upload(b"Ref No,Amount Paid\nR-1,1\n")
        assert shop.run(waiting).unused_columns is None
        read, _ = shop.trial(b"Ref No,Amount Paid\nR-2,1\n")
        assert shop.run(read).unused_columns == []


def test_a_refused_file_still_says_which_headings_were_unused(shop: Shop) -> None:
    with composed(shop.kind()):
        run_id, _ = shop.trial(_file(*_numbered(301)))
        run = shop.run(run_id)
        assert (run.status, run.unused_columns) == (RunStatus.FAILED, ["note"])


def test_the_headings_are_kept_for_a_file_worked_in_parts(shop: Shop) -> None:
    data = b"Ref No,Colour,Amount Paid\nR-1,red,1\nR-2,blue,2\n"
    with composed(shop.kind()):
        run_id, source, stored = _plan(shop, data, rows=1)
        _settle(shop, run_id, stored, validate_claimed_partition)
        assert shop.run(run_id).unused_columns == ["Colour"]
        with shop.tx() as db:
            applied = promote(db, shop.caller, run_id=run_id, source=source).run.id
        _settle(shop, applied, stored, apply_claimed_partition)
        run = shop.run(applied)
        assert (run.status, run.unused_columns) == (RunStatus.COMPLETED, ["Colour"])


def test_promotion_copies_what_the_check_remembered(shop: Shop) -> None:
    original, digest = uuid.uuid4(), "c" * 64
    with composed(shop.kind()):
        run_id, source = shop.trial(_file("R-1,1"))
        with shop.tx() as db:
            trial = db.get(ImportRun, run_id)
            trial.original_file_id = original
            trial.original_checksum_sha256 = digest
            trial.protective_apostrophe = True
        with shop.tx() as db:
            run = promote(db, shop.caller, run_id=run_id, source=source).run
            assert (
                run.unused_columns,
                run.original_file_id,
                run.original_checksum_sha256,
                run.protective_apostrophe,
            ) == (["note"], original, digest, True)


# ── the row a spreadsheet shows ─────────────────────────────────────────────


@pytest.mark.parametrize("mode", list(ImportMode))
def test_the_source_row_counts_empty_rows_and_not_lines(
    shop: Shop, mode: ImportMode
) -> None:
    seen: list[tuple[int, ...]] = []

    def check(context: KindContext, record: ImportRecord) -> Any:
        seen.append(record.source_rows)
        return amount_check(context, record)

    expected = [(1, 4), (2, 5), (3, 7)]
    with composed(shop.kind(check=check)):
        applied = shop.promoted(GAPPED, mode)
        if mode is ImportMode.ALL_OR_NOTHING:
            shop.atomic(applied, GAPPED)
        else:
            shop.chunk(applied, GAPPED)
        run = shop.run(applied)
        assert run.status == RunStatus.COMPLETED
        assert _source_rows(shop, run.source_run_id) == expected
        assert _source_rows(shop, applied) == expected
    assert set(seen) == {(4,), (5,), (7,)}


def test_the_source_row_is_right_in_the_second_part(shop: Shop) -> None:
    expected = [(1, 4), (2, 5), (3, 7)]
    with composed(shop.kind()):
        run_id, source, stored = _plan(shop, GAPPED, rows=2)
        assert len(stored) == 2
        _settle(shop, run_id, stored, validate_claimed_partition)
        with shop.tx() as db:
            applied = promote(db, shop.caller, run_id=run_id, source=source).run.id
        _settle(shop, applied, stored, apply_claimed_partition)
        assert shop.run(applied).status == RunStatus.COMPLETED
        assert _source_rows(shop, run_id) == expected
        assert _source_rows(shop, applied) == expected


def test_a_part_shows_its_reader_only_the_files_own_headings() -> None:
    source = SourceDocument(
        file_id=uuid.uuid4(), checksum_sha256=hashlib.sha256(GAPPED).hexdigest()
    )
    parts = list(
        iter_csv_partitions(
            source, open_source=lambda: io.BytesIO(GAPPED), partition_rows=2
        )
    )
    assert [part.source_rows for part in parts] == [(4, 5), (7,)]
    for part in parts:
        columns, rows = decode(
            part.data,
            source=SourceDocument(
                file_id=source.file_id, checksum_sha256=part.checksum_sha256
            ),
        )
        assert columns == ("Ref No", "Amount Paid", "note")
        assert all(set(row) == set(columns) for row in rows)


def test_a_part_registered_without_row_numbers_is_saved_and_shows_none(
    shop: Shop,
) -> None:
    with composed(shop.kind()):
        run_id, source, stored = _plan(shop, GAPPED, rows=2, numbers=False)
        _settle(shop, run_id, stored, validate_claimed_partition)
        with shop.tx() as db:
            applied = promote(db, shop.caller, run_id=run_id, source=source).run.id
        _settle(shop, applied, stored, apply_claimed_partition)
        assert shop.run(applied).status == RunStatus.COMPLETED
        assert _source_rows(shop, applied) == [(1, None), (2, None), (3, None)]


@pytest.mark.parametrize("numbers", ((4,), (4, 5, 6), (5, 4), (4, 4), (1, 4)))
def test_row_numbers_that_cannot_be_a_parts_rows_are_refused(
    numbers: tuple[int, ...],
) -> None:
    with pytest.raises(PartitionPlanInvalid, match="source rows"):
        PartitionDescriptor(0, 0, 2, uuid.uuid4(), "a" * 64, 1, numbers)


def test_the_row_numbers_belong_to_the_immutable_plan(shop: Shop) -> None:
    with composed(shop.kind()):
        run_id, source, _ = _plan(shop, GAPPED, rows=10)
        with shop.tx() as db:
            (part,) = db.scalars(
                select(ImportPartition).where(ImportPartition.run_id == run_id)
            )
            same = PartitionDescriptor(
                part.ordinal,
                part.start_row,
                part.row_count,
                part.partition_file_id,
                part.partition_checksum_sha256,
                part.byte_size,
                tuple(part.source_rows),
            )
        for numbers in ((4, 5, 8), None):
            other = dataclasses.replace(same, source_rows=numbers)
            with pytest.raises(PartitionPlanInvalid, match="immutable"):
                with shop.tx() as db:
                    register_partition_plan(
                        db,
                        shop.caller,
                        run_id=run_id,
                        source=source,
                        descriptors=(other,),
                    )
        with shop.tx() as db:
            register_partition_plan(
                db, shop.caller, run_id=run_id, source=source, descriptors=(same,)
            )


@pytest.mark.parametrize("mode", list(ImportMode))
def test_a_users_column_may_have_any_name(shop: Shop, mode: ImportMode) -> None:
    heading = "dotmac_imports:source_row"
    data = f"Ref No,Amount Paid,{heading}\nR-1,1,999\n".encode()
    source = SourceDocument(
        file_id=uuid.uuid4(), checksum_sha256=hashlib.sha256(data).hexdigest()
    )
    (part,) = iter_csv_partitions(source, open_source=lambda: io.BytesIO(data))
    for read in (data, part.data):
        columns, rows = decode(
            read,
            source=SourceDocument(
                file_id=source.file_id,
                checksum_sha256=hashlib.sha256(read).hexdigest(),
            ),
        )
        assert columns == ("Ref No", "Amount Paid", heading)
        assert rows[0][heading] == "999"
    with composed(shop.kind()):
        if mode is ImportMode.ALL_OR_NOTHING:
            run_id, _ = shop.trial(data, mode)
        else:
            run_id, _, stored = _plan(shop, data, rows=1)
            _settle(shop, run_id, stored, validate_claimed_partition)
        assert shop.run(run_id).unused_columns == [heading]
        assert _source_rows(shop, run_id) == [(1, 2)]


@pytest.mark.parametrize("parts", (False, True))
def test_grouped_records_keep_each_rows_own_number(shop: Shop, parts: bool) -> None:
    data = b"Ref No,Amount Paid\nA,1\n\nA,2\n\n\nB,3\n"
    seen: list[tuple[int, ...]] = []

    def check(context: KindContext, record: ImportRecord) -> Any:
        seen.append(record.source_rows)
        return ()

    with composed(shop.kind(check=check, record_key=("reference",))):
        if parts:
            run_id, _, stored = _plan(shop, data, rows=10)
            _settle(shop, run_id, stored, validate_claimed_partition)
        else:
            run_id, _ = shop.trial(data, ImportMode.GOOD_ROWS)
        assert _source_rows(shop, run_id) == [(1, 2), (2, 4), (3, 7)]
    assert seen == [(2, 4), (7,)]


def test_an_import_that_stops_goes_on_with_the_same_numbers(shop: Shop) -> None:
    with composed(shop.kind()):
        applied = shop.promoted(GAPPED, ImportMode.GOOD_ROWS)
        assert shop.chunk(applied, GAPPED, size=1).status == RunStatus.RUNNING
        shop.engine.dispose()
        while shop.chunk(applied, GAPPED, size=1).status == RunStatus.RUNNING:
            pass
        run = shop.run(applied)
        assert (run.status, run.unused_columns) == (RunStatus.COMPLETED, ["note"])
        assert _source_rows(shop, applied) == [(1, 4), (2, 5), (3, 7)]


def test_parts_with_different_headings_keep_all_of_them(shop: Shop) -> None:
    bodies = (
        b"Ref No,Amount Paid,Colour\nR-1,1,red\n",
        b"Ref No,Amount Paid,Size\nR-2,2,42\n",
    )
    source = SourceDocument(file_id=uuid.uuid4(), checksum_sha256="d" * 64)
    stored = {uuid.uuid4(): body for body in bodies}
    plan = [
        PartitionDescriptor(
            index, index, 1, file_id, hashlib.sha256(body).hexdigest(), len(body)
        )
        for index, (file_id, body) in enumerate(stored.items())
    ]
    with composed(shop.kind()):
        with shop.tx() as db:
            run_id = create_dry_run(
                db,
                shop.caller,
                kind=KIND,
                source=source,
                mapping=MAPPING,
                mode=ImportMode.GOOD_ROWS,
            ).id
            register_partition_plan(
                db, shop.caller, run_id=run_id, source=source, descriptors=plan
            )
        _settle(shop, run_id, stored, validate_claimed_partition)
        assert shop.run(run_id).unused_columns == ["Colour", "Size"]


@pytest.mark.parametrize("row", (4, 99))
def test_an_issue_naming_a_row_the_file_does_not_have_is_refused(
    shop: Shop, row: int
) -> None:
    def check_file(context: KindContext, records: Any) -> Any:
        return (ImportIssue("unbalanced", "does not add up", row=row),)

    with composed(shop.kind(check_file=check_file)):
        with pytest.raises(ValueError, match="row_numbers"):
            shop.trial(GAPPED)


def test_a_records_wrong_row_does_not_hide_its_reason(shop: Shop) -> None:
    def write(context: KindContext, record: ImportRecord) -> Any:
        raise RowRejected("closed", "that account is closed", row=99)

    with composed(shop.kind(write=write)):
        applied = shop.promoted(GAPPED)
        shop.atomic(applied, GAPPED)
        run = shop.run(applied)
    assert (run.status, run.error_code, run.error_message, run.error_row) == (
        RunStatus.FAILED,
        "closed",
        "that account is closed",
        4,
    )


@pytest.mark.parametrize(
    "numbers",
    (((4, 5), (4, 5)), ((5, 6), (2, 3)), ((2, 4), (4, 5))),
)
def test_row_numbers_must_rise_from_one_part_to_the_next(
    shop: Shop, numbers: tuple[tuple[int, int], ...]
) -> None:
    source = SourceDocument(file_id=uuid.uuid4(), checksum_sha256="d" * 64)
    plan = [
        PartitionDescriptor(
            index, index * 2, 2, uuid.uuid4(), "a" * 64, 1, part_numbers
        )
        for index, part_numbers in enumerate(numbers)
    ]
    with composed(shop.kind()):
        with pytest.raises(PartitionPlanInvalid, match="rise"):
            with shop.tx() as db:
                run = create_dry_run(
                    db,
                    shop.caller,
                    kind=KIND,
                    source=source,
                    mapping=MAPPING,
                    mode=ImportMode.GOOD_ROWS,
                )
                register_partition_plan(
                    db, shop.caller, run_id=run.id, source=source, descriptors=plan
                )


def test_a_row_number_the_column_cannot_hold_is_refused() -> None:
    PartitionDescriptor(0, 0, 1, uuid.uuid4(), "a" * 64, 1, (2**31 - 1,))
    with pytest.raises(PartitionPlanInvalid, match="source rows"):
        PartitionDescriptor(0, 0, 1, uuid.uuid4(), "a" * 64, 1, (2**31,))


def test_a_row_that_only_says_something_without_a_heading_is_the_same_in_parts(
    shop: Shop,
) -> None:
    data = b"Ref No,,Amount Paid\nR-1,,1\n,note,\n\nR-2,x,2\nR-3\n"
    source = SourceDocument(
        file_id=uuid.uuid4(), checksum_sha256=hashlib.sha256(data).hexdigest()
    )
    parts = list(
        iter_csv_partitions(
            source, open_source=lambda: io.BytesIO(data), partition_rows=1
        )
    )
    read = []
    for part in parts:
        _, rows = decode(
            part.data,
            source=SourceDocument(
                file_id=source.file_id, checksum_sha256=part.checksum_sha256
            ),
        )
        read.extend(rows)
    assert tuple(read) == decode(data, source=source)[1]
    assert [n for part in parts for n in part.source_rows] == [2, 3, 5, 6]

    with composed(shop.kind()):
        whole, _ = shop.trial(data, ImportMode.GOOD_ROWS)
        cut, _, stored = _plan(shop, data, rows=1)
        _settle(shop, cut, stored, validate_claimed_partition)

        def outcomes(run_id: uuid.UUID) -> list[tuple[Any, ...]]:
            with shop.tx() as db:
                return [
                    (o.source_row, o.row_fingerprint_sha256, o.status, o.error_code)
                    for o in get_run_outcomes(db, shop.caller, run_id=run_id)
                ]

        assert outcomes(cut) == outcomes(whole)
        assert [o[0] for o in outcomes(cut)] == [2, 3, 5, 6]


def _refuses_the_third(context: KindContext, record: ImportRecord) -> Mapping[str, Any]:
    if record.first["reference"] == "R-3":
        raise RowRejected("closed", "that account is closed", row=record.row_numbers[0])
    return {}


def _breaks_on_the_third(context: KindContext, record: ImportRecord) -> Any:
    if record.first["reference"] == "R-3":
        raise KeyError("boom")
    return {}


def _refuses_the_third_unnamed(context: KindContext, record: ImportRecord) -> Any:
    if record.first["reference"] == "R-3":
        raise RowRejected("closed", "that account is closed")
    return {}


@pytest.mark.parametrize(
    "write",
    (_refuses_the_third, _refuses_the_third_unnamed, _breaks_on_the_third),
)
def test_the_run_names_the_spreadsheet_row_that_stopped_it(
    shop: Shop, write: Any
) -> None:
    with composed(shop.kind(write=write)):
        applied = shop.promoted(GAPPED)
        if write is _breaks_on_the_third:
            with pytest.raises(KeyError):
                shop.atomic(applied, GAPPED)
        else:
            shop.atomic(applied, GAPPED)
        assert shop.run(applied).error_row == 7


def test_a_whole_file_refusal_names_the_spreadsheet_row(shop: Shop) -> None:
    def check_file(context: KindContext, records: Any) -> Any:
        return (ImportIssue("unbalanced", "does not add up", row=3),)

    with composed(shop.kind(check_file=check_file)):
        run_id, _ = shop.trial(GAPPED)
        assert shop.run(run_id).error_row == 7


# ── limits ──────────────────────────────────────────────────────────────────


def _checked(shop: Shop, count: int, mode: ImportMode) -> Any:
    data = _file(*_numbered(count))
    run_id, _ = shop.upload(data, mode)
    with shop.tx() as db:
        validate_next_chunk(
            db, shop.caller, run_id=run_id, data=data, chunk_size=10_000
        )
    return shop.run(run_id)


@pytest.mark.parametrize(
    ("mode", "limit"),
    ((ImportMode.ALL_OR_NOTHING, 300), (ImportMode.GOOD_ROWS, 5000)),
)
def test_the_row_limit_of_each_mode(shop: Shop, mode: ImportMode, limit: int) -> None:
    with composed(shop.kind()):
        assert _checked(shop, limit, mode).status == RunStatus.DRY_RUN_READY
        over = _checked(shop, limit + 1, mode)
        assert (over.status, over.error_code) == (
            RunStatus.FAILED,
            "row_limit_exceeded",
        )
        assert f"limit of {limit} rows" in over.error_message


def _stored(shop: Shop) -> tuple[int, int]:
    return (
        shop.scalar("SELECT count(*) FROM mod_imports.import_runs"),
        shop.scalar("SELECT count(*) FROM mod_imports.import_partitions"),
    )


def test_the_good_rows_limit_holds_for_parts(shop: Shop) -> None:
    with composed(shop.kind()):
        _plan(shop, _file(*_numbered(5000)), rows=1000)
        kept = _stored(shop)
        with pytest.raises(MalformedSource, match="limit of 5000 rows"):
            _plan(shop, _file(*_numbered(5001)), rows=1000)
        # The rollback takes the run with its parts.
        assert kept == (1, 5) and _stored(shop) == kept


def test_a_changed_setting_takes_effect(shop: Shop) -> None:
    shop.setting("all_or_nothing.max_rows", 400)
    shop.setting("good_rows.max_rows", 2)
    with composed(shop.kind()):
        atomic = _checked(shop, 301, ImportMode.ALL_OR_NOTHING)
        assert atomic.status == RunStatus.DRY_RUN_READY
        good = _checked(shop, 3, ImportMode.GOOD_ROWS)
        assert "limit of 2 rows" in good.error_message
        with pytest.raises(MalformedSource, match="limit of 2 rows"):
            _plan(shop, _file(*_numbered(3, "P")), rows=1)


@pytest.mark.parametrize(
    ("mode", "parts"),
    (
        (ImportMode.ALL_OR_NOTHING, False),
        (ImportMode.GOOD_ROWS, False),
        (ImportMode.GOOD_ROWS, True),
    ),
)
def test_a_limit_lowered_after_the_check_is_refused_at_promotion(
    shop: Shop, mode: ImportMode, parts: bool
) -> None:
    data = _file(*_numbered(3))
    with composed(shop.kind()):
        if parts:
            run_id, source, stored = _plan(shop, data, rows=2)
            _settle(shop, run_id, stored, validate_claimed_partition)
        else:
            run_id, source = shop.trial(data, mode)
        shop.setting("all_or_nothing.max_rows", 2)
        shop.setting("good_rows.max_rows", 2)
        with pytest.raises(PromotionRefused, match="limit of 2 rows"):
            with shop.tx() as db:
                promote(db, shop.caller, run_id=run_id, source=source)


def test_promotion_reads_the_limit_afresh(shop: Shop) -> None:
    data = _file(*_numbered(3))
    shop.setting("good_rows.max_rows", 5)
    with composed(shop.kind()):
        run_id, source = shop.trial(data, ImportMode.GOOD_ROWS)
        with shop.tx() as db:
            held = db.scalars(
                select(DomainSetting).where(DomainSetting.key == "good_rows.max_rows")
            ).all()
            assert held
            with shop.tx() as other:
                other.execute(
                    text(
                        "UPDATE public.domain_settings SET value_text = '2' "
                        "WHERE key = 'good_rows.max_rows'"
                    )
                )
            with pytest.raises(PromotionRefused, match="limit of 2 rows"):
                promote(db, shop.caller, run_id=run_id, source=source)


@pytest.mark.parametrize("mode", list(ImportMode))
def test_a_file_the_reader_will_not_read_ends_with_the_tenants_limit(
    shop: Shop, mode: ImportMode
) -> None:
    limit = 300 if mode is ImportMode.ALL_OR_NOTHING else 5000
    with composed(shop.kind()):
        run = _checked(shop, 50_001, mode)
    assert (run.status, run.error_code) == (RunStatus.FAILED, "row_limit_exceeded")
    assert f"limit of {limit} rows" in run.error_message
    assert run.unused_columns == ["note"]


@pytest.mark.parametrize("mode", list(ImportMode))
def test_a_limit_lowered_after_promotion_does_not_stop_the_import(
    shop: Shop, mode: ImportMode
) -> None:
    data = _file(*_numbered(3))
    with composed(shop.kind()):
        applied = shop.promoted(data, mode)
        shop.setting("all_or_nothing.max_rows", 1)
        shop.setting("good_rows.max_rows", 1)
        if mode is ImportMode.ALL_OR_NOTHING:
            shop.atomic(applied, data)
        else:
            shop.chunk(applied, data, size=2)
            shop.chunk(applied, data, size=2)
        assert shop.run(applied).status == RunStatus.COMPLETED
    assert len(shop.references()) == 3


@pytest.mark.parametrize("lowered", ("before the first worker", "between parts"))
@pytest.mark.parametrize("order", ((0, 1), (1, 0)))
def test_a_limit_lowered_after_promotion_does_not_stop_the_parts(
    shop: Shop, lowered: str, order: tuple[int, int]
) -> None:
    data = _file(*_numbered(4))
    with composed(shop.kind()):
        run_id, source, stored = _plan(shop, data, rows=2)
        _settle(shop, run_id, stored, validate_claimed_partition)
        with shop.tx() as db:
            applied = promote(db, shop.caller, run_id=run_id, source=source).run.id
        if lowered == "before the first worker":
            shop.setting("good_rows.max_rows", 1)
        prepared = []
        for _ in order:
            with shop.tx() as db:
                claim = claim_partition(db, shop.caller, run_id=applied)
            prepared.append(
                read_claimed_partition(
                    claim, open_partition=lambda f: io.BytesIO(stored[f])
                )
            )
        for turn, index in enumerate(order):
            if turn and lowered == "between parts":
                shop.setting("good_rows.max_rows", 1)
            with shop.tx() as db:
                apply_claimed_partition(db, shop.caller, prepared[index])
        assert shop.run(applied).status == RunStatus.COMPLETED
    assert len(shop.references()) == 4


# ── another tenant ──────────────────────────────────────────────────────────


def test_another_tenant_sees_nothing_of_what_a_run_remembers(
    shop: Shop, database: tuple[str, str]
) -> None:
    other = Shop(database)
    try:
        with composed(shop.kind()):
            run_id, _ = shop.trial(b"Ref No,Amount Paid,Secret\nR-1,1,x\n")
            for read in (get_run, get_run_outcomes):
                with pytest.raises(ImportRunNotFound), other.tx() as db:
                    read(db, other.people.add(RIGHT), run_id=run_id)
        for table in ("import_runs", "import_run_rows"):
            column = "id" if table == "import_runs" else "run_id"
            with other.tx() as db:
                found = db.execute(
                    text(
                        f"SELECT count(*) FROM mod_imports.{table} "  # noqa: S608
                        f"WHERE {column} = :id"
                    ),
                    {"id": run_id},
                ).scalar_one()
            assert found == 0
    finally:
        other.engine.dispose()


# ── im_0003, up, down and up ────────────────────────────────────────────────


def _downgrade_to_0002(admin_url: str) -> None:
    from tests import test_imports_fixes_pg as fixes

    fixes._downgrade(admin_url, "im_0002_modes_cancel_claims")


def test_im_0003_goes_up_down_and_up_on_filled_tables(tmp_path: Path) -> None:
    old = tmp_path / "im_0002"
    old.mkdir()
    for name in ("im_0001_import_runs.py", "im_0002_modes_cancel_claims.py"):
        shutil.copy(IMPORTS_VERSIONS / name, old)
    data = _file("R-1,1", "R-2,2")
    with _scratch() as urls:
        _upgrade(urls[0], old)
        legacy = Legacy(urls[0])
        trial = legacy.run(data, status="dry_run_ready", dry_run=True, saved=(1, 2))
        legacy.run(data, status="completed", dry_run=False, saved=(1, 2), source=trial)
        runs = "SELECT id, status, mode, total_rows FROM mod_imports.import_runs"
        rows = "SELECT id, row_number, status FROM mod_imports.import_run_rows"
        before = (sorted(_query(urls[0], runs)), sorted(_query(urls[0], rows)))

        def unchanged() -> None:
            assert (
                sorted(_query(urls[0], runs)),
                sorted(_query(urls[0], rows)),
            ) == before
            assert all(row[1] and row[2] for row in _query(urls[0], _FORCED))

        _upgrade(urls[0], IMPORTS_VERSIONS)
        unchanged()
        new = (
            "SELECT DISTINCT unused_columns::text, original_file_id, "
            "original_checksum_sha256, protective_apostrophe "
            "FROM mod_imports.import_runs"
        )
        assert _query(urls[0], new) == [(None, None, None, None)]

        def put(assignment: str) -> None:
            _as_superuser(
                urls[0],
                f"UPDATE mod_imports.import_runs SET {assignment} "  # noqa: S608
                "WHERE id = :id",
                id=trial,
            )

        put("original_file_id = gen_random_uuid()")
        with pytest.raises(ProgrammingError, match="original file"):
            _downgrade_to_0002(urls[0])
        put("original_file_id = NULL, protective_apostrophe = true")
        with pytest.raises(ProgrammingError, match="apostrophe"):
            _downgrade_to_0002(urls[0])
        unchanged()
        put("protective_apostrophe = false, unused_columns = '[\"Colour\"]'")
        _downgrade_to_0002(urls[0])
        unchanged()
        _upgrade(urls[0], IMPORTS_VERSIONS)
        unchanged()
        assert _query(urls[0], new) == [(None, None, None, None)]
