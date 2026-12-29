"""What a reader is shown: run list, pages of rows, state words, hidden reasons.

On PostgreSQL, with the made-up kind of `tests/test_imports_engine_pg.py`. Its
reasons carry a made-up code that only some readers may see.
"""

from __future__ import annotations

import dataclasses
import inspect
import re
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

import dotmac_imports
import pytest
from dotmac_imports import (
    CancelRefused,
    ColumnMapping,
    FileBeingApplied,
    ImportCaller,
    ImportIssue,
    ImportKind,
    ImportMode,
    ImportRecord,
    ImportRefused,
    ImportRun,
    ImportRunNotFound,
    ImportRunRow,
    ImportsError,
    KindContext,
    PromotionRefused,
    RowRejected,
    RowStatus,
    RunState,
    SourceDocument,
    UnknownImportKind,
    assign_work,
    create_dry_run,
    earlier_imports,
    get_run,
    get_run_outcomes,
    get_run_rows,
    give_up_run,
    list_runs,
    promote,
    request_cancel,
    run_atomic_apply,
    validate_next_chunk,
)
from dotmac_kernel.signed_in import SignedInPerson
from sqlalchemy.orm import Session

from tests import test_imports_engine_pg as engine
from tests.imports_kit import (
    PRICE_RIGHT,
    RIGHT,
    SEE_ALL_PERMISSION,
    amount_check,
    composed,
    fields,
)
from tests.test_imports_engine_pg import (
    KIND,
    Shop,
    _as_superuser,
    _file,
    _parts,
    _settle_all,
)

database, shop = engine.database, engine.shop  # the same fixtures

CODE_RIGHT = "widgets.codes.read"
CODE = "C-0001"
MAPPING = ColumnMapping((("amount", "Amount Paid"), ("reference", "Ref No")))


def _hide_codes(db: Any, reader: ImportCaller) -> Callable[[str], str]:
    person = reader.people(db, reader.tenant_id, reader.person_id)
    if person is not None and CODE_RIGHT in person.permissions:
        return lambda reason: reason
    return lambda reason: re.sub(r"C-\d{4}", "another record", reason)


def _check(context: KindContext, record: ImportRecord) -> Sequence[ImportIssue]:
    if record.first["amount"] == "x":
        return [ImportIssue("taken", f"{CODE} holds this already")]
    return amount_check(context, record)


def _kind(shop: Shop, **changes: Any) -> ImportKind:
    """Refuses amount "x" at the check and reference R-9 when saving, with a code.
    A reference starting with S is already there."""

    def write(context: KindContext, record: ImportRecord) -> Mapping[str, object]:
        if record.first["reference"] == "R-9":
            raise RowRejected("taken", f"{CODE} holds this already")
        return shop.write(context, record)

    def exists(context: KindContext, record: ImportRecord) -> bool:
        return record.first["reference"].startswith("S")

    declared: dict[str, Any] = {
        "check": _check,
        "write": write,
        "exists": exists,
        "show_reason": _hide_codes,
    }
    declared.update(changes)
    return shop.kind(**declared)


def _run_row(shop: Shop, run_id: uuid.UUID, columns: str) -> Any:
    with shop.tx() as db:
        run = db.get(ImportRun, run_id)
        return tuple(getattr(run, name) for name in columns.split())


def _force(shop: Shop, run_id: uuid.UUID, assignment: str) -> None:
    _as_superuser(
        shop.url,
        f"UPDATE mod_imports.import_runs SET {assignment} WHERE id = :id",  # noqa: S608
        id=run_id,
    )


def _source_of(shop: Shop, run_id: uuid.UUID) -> SourceDocument:
    file_id, checksum = _run_row(shop, run_id, "source_file_id source_checksum_sha256")
    return SourceDocument(file_id=file_id, checksum_sha256=checksum)


def _saved_refused(shop: Shop, amount: int = 1) -> uuid.UUID:
    """A real all-or-nothing import refused at its second row, with a code."""
    data = _file(f"R-1,{amount}", f"R-9,{amount}")
    applied = shop.promoted(data)
    shop.atomic(applied, data)
    return applied


def _lines(shop: Shop, caller: ImportCaller, **options: Any) -> list[Any]:
    with shop.tx() as db:
        return list(list_runs(db, caller, **options).lines)


def _shown_id(line: Any) -> uuid.UUID:
    return (line.imported or line.check).id


def _reasons(shop: Shop, caller: ImportCaller, run_id: uuid.UUID) -> list[str]:
    """Every reason the readings of one run give this reader."""
    with shop.tx() as db:
        found = [get_run(db, caller, run_id=run_id).error_message]
        found += [
            row.error_message for row in get_run_outcomes(db, caller, run_id=run_id)
        ]
        found += [
            row.error_message for row in get_run_rows(db, caller, run_id=run_id).rows
        ]
        for line in list_runs(db, caller).lines:
            found += [
                view.error_message
                for view in (line.check, line.imported)
                if view is not None and view.id == run_id
            ]
    return [reason for reason in found if reason]


# ── every public reading is accounted for ──────────────────────────────────

_NOT_A_READING = {
    "apply_atomic": "counts and state only",
    "apply_claimed_partition": "counts only",
    "apply_mapping": "the caller's own bytes; no run",
    "apply_next_chunk": "counts and state only",
    "assign_work": "a yes or no",
    "auto_map": "the caller's own headings; no run",
    "claim_partition": "file identity of a part, for a worker",
    "decode": "the caller's own bytes; no run",
    "decode_csv": "the caller's own bytes; no run",
    "finalize_partitioned_run": "a yes or no",
    "get_kind": "a declaration",
    "give_up_run": "a yes or no, for workers",
    "iter_csv_partitions": "the caller's own bytes; no run",
    "load_partition_manifest": "the caller's own file; no run",
    "mapped_rows": "the caller's own bytes; no run",
    "normalize_column": "text in, text out",
    "parse_partition_manifest": "the caller's own file; no run",
    "parse_partition_manifest_unpinned": "the caller's own file; no run",
    "preview": "the caller's own bytes; a page shows it to the starter only",
    "read_claimed_partition": "raw rows for the worker that holds the claim",
    "read_csv": "the caller's own bytes; no run",
    "register_manifest_plan": "part records: file ids and checksums",
    "register_partition_plan": "part records: file ids and checksums",
    "render_partition_manifest": "the caller's own plan; no run",
    "request_cancel": "counts and state only",
    "run_atomic_apply": "counts and state only",
    "start_atomic_apply": "counts and state only",
    "validate_claimed_partition": "counts only",
    "validate_next_chunk": "counts and state only",
    "do_next_step": "carries a run on; answers only whether more is to do",
    "verify_manifest_partitions": "the caller's own plan; no run",
    "versions_dir": "where the migrations are",
}


def _read_list(db: Any, caller: ImportCaller, ids: Mapping[str, Any]) -> Any:
    return list_runs(db, caller)


def _read_promote(db: Any, caller: ImportCaller, ids: Mapping[str, Any]) -> Any:
    return promote(db, caller, run_id=ids["ready"], source=ids["source"])


def _read_create(db: Any, caller: ImportCaller, ids: Mapping[str, Any]) -> Any:
    return create_dry_run(db, caller, kind=KIND, source=ids["source"], mapping=MAPPING)


_READINGS: dict[str, Callable[[Any, ImportCaller, Mapping[str, Any]], Any]] = {
    "get_run": lambda db, c, ids: get_run(db, c, run_id=ids["refused"]),
    "get_run_outcomes": lambda db, c, ids: get_run_outcomes(
        db, c, run_id=ids["refused"]
    ),
    "get_run_rows": lambda db, c, ids: get_run_rows(db, c, run_id=ids["refused"]),
    "list_runs": _read_list,
    "earlier_imports": lambda db, c, ids: earlier_imports(db, c, run_id=ids["ready"]),
    "promote": _read_promote,
    "create_dry_run": _read_create,
}


def _everything(value: Any) -> list[Any]:
    """The value and all it holds."""
    found = [value]
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        for item in dataclasses.fields(value):
            found += _everything(getattr(value, item.name))
    elif isinstance(value, tuple | list):
        for item in value:
            found += _everything(item)
    elif isinstance(value, dict):
        for item in value.values():
            found += _everything(item)
    return found


def test_every_exported_function_is_a_reading_or_says_why_not() -> None:
    exported = {
        name
        for name in dotmac_imports.__all__
        if inspect.isfunction(getattr(dotmac_imports, name))
    }
    assert not set(_READINGS) & set(_NOT_A_READING)
    assert exported == set(_READINGS) | set(_NOT_A_READING)


def test_no_reading_shows_a_code_or_the_stored_run(shop: Shop) -> None:
    with composed(_kind(shop)):
        refused = _saved_refused(shop)
        ready, source = shop.trial(_file("R-2,2"))
        holder = shop.people.add(RIGHT, CODE_RIGHT, SEE_ALL_PERMISSION)
        ids = {"refused": refused, "ready": ready, "source": source}
        stored = _run_row(shop, refused, "error_message")
        assert CODE in stored[0]
        for name, read in _READINGS.items():
            # A refused promotion would spoil the next pass: rolled back.
            for caller, sees in ((shop.caller, False), (holder, True)):
                if name in ("promote", "create_dry_run") and sees:
                    continue
                with shop.tx() as db:
                    result = read(db, caller, ids)
                    held = _everything(result)
                    db.rollback()
                assert not [v for v in held if isinstance(v, ImportRun)], name
                texts = [v for v in held if isinstance(v, str)]
                if not sees:
                    assert not [t for t in texts if CODE in t], name
                elif name.startswith("get_run") or name == "list_runs":
                    assert [t for t in texts if CODE in t], name
        assert _run_row(shop, refused, "error_message") == stored


def test_hiding_follows_the_readers_right_now_and_stores_nothing(
    shop: Shop,
) -> None:
    with composed(_kind(shop)):
        reader = shop.people.add(RIGHT, CODE_RIGHT)
        data = _file("R-1,x", "R-2,2")
        run_id, source = shop.trial(data, ImportMode.GOOD_ROWS, caller=reader)
        assert all(CODE in reason for reason in _reasons(shop, reader, run_id))
        shop.people.rights[reader.person_id] = {RIGHT}
        hidden = _reasons(shop, reader, run_id)
        assert hidden and not [reason for reason in hidden if CODE in reason]
        # Another person's run, opened with see_all: the reader's right counts.
        supervisor = shop.people.add(RIGHT, SEE_ALL_PERMISSION)
        assert not [r for r in _reasons(shop, supervisor, run_id) if CODE in r]
        with shop.tx() as db:
            assert all(
                CODE in row.error_message
                for row in db.query(ImportRunRow).filter_by(run_id=run_id)
                if row.error_message and row.status == RowStatus.ERROR
            )
        # The real import takes the trial's refusal over in full.
        with shop.tx() as db:
            applied = promote(db, reader, run_id=run_id, source=source).run.id
        with shop.tx() as db:
            engine.apply_next_chunk(db, reader, run_id=applied, data=data)
        shop.people.rights[reader.person_id] = {RIGHT, CODE_RIGHT}
        assert [r for r in _reasons(shop, reader, applied) if CODE in r]


def test_a_kind_without_a_rule_shows_the_reason_as_it_is(shop: Shop) -> None:
    with composed(_kind(shop, show_reason=None)):
        refused = _saved_refused(shop)
        assert all(CODE in reason for reason in _reasons(shop, shop.caller, refused))


def test_a_rule_that_answers_no_text_fails_the_reading(shop: Shop) -> None:
    with composed(_kind(shop, show_reason=lambda db, reader: lambda reason: None)):
        refused = _saved_refused(shop)
        with pytest.raises(TypeError), shop.tx() as db:
            get_run(db, shop.caller, run_id=refused)


# ── earlier imports of the same file ────────────────────────────────────────


def test_an_earlier_import_is_named_only_to_who_may_open_it(shop: Shop) -> None:
    data = _file("R-1,1")
    with composed(_kind(shop)):
        first = shop.promoted(data)
        shop.atomic(first, data)
        _force(shop, first, "file_name = 'made-up.csv'")
        other = shop.people.add(RIGHT)
        theirs, source = shop.trial(data, caller=other)
        with shop.tx() as db:
            warning = earlier_imports(db, other, run_id=theirs)
        assert (warning.loaded_before, warning.earlier) == (True, ())
        with shop.tx() as db:
            promotion = promote(db, other, run_id=theirs, source=source)
            assert (promotion.loaded_before, promotion.earlier) == (True, ())
            db.rollback()
        for reader in (
            shop.caller,
            shop.people.add(RIGHT, SEE_ALL_PERMISSION),
        ):
            mine, _ = shop.trial(data, caller=reader)
            with shop.tx() as db:
                warning = earlier_imports(db, reader, run_id=mine)
            assert warning.loaded_before
            (item,) = warning.earlier
            assert (item.run_id, item.file_name, item.started_by, item.ok_rows) == (
                first,
                "made-up.csv",
                str(shop.caller.person_id),
                1,
            )
        watcher = shop.people.add(RIGHT, SEE_ALL_PERMISSION)
        watched, _ = shop.trial(data, caller=watcher)
        with shop.tx() as db:
            assert earlier_imports(db, watcher, run_id=watched).earlier
        shop.people.rights[watcher.person_id] = {RIGHT}
        with shop.tx() as db:
            warning = earlier_imports(db, watcher, run_id=watched)
        assert (warning.loaded_before, warning.earlier) == (True, ())
        fresh, _ = shop.trial(_file("R-2,2"))
        with shop.tx() as db:
            warning = earlier_imports(db, shop.caller, run_id=fresh)
        assert (warning.loaded_before, warning.earlier) == (False, ())


def test_an_earlier_import_with_a_stricter_field_needs_that_right(
    shop: Shop,
) -> None:
    data = _file("R-1,1")
    with composed(_kind(shop, fields=fields(price_right=PRICE_RIGHT))):
        priced = shop.people.add(RIGHT, PRICE_RIGHT)
        first = shop.promoted(data, caller=priced)
        run_atomic_apply(shop.tx, priced, run_id=first, data=data)
        plain = shop.people.add(RIGHT, SEE_ALL_PERMISSION)
        source = SourceDocument(
            file_id=uuid.uuid4(),
            checksum_sha256=_source_of(shop, first).checksum_sha256,
        )
        with shop.tx() as db:
            mine = create_dry_run(
                db,
                plain,
                kind=KIND,
                source=source,
                mapping=ColumnMapping((("reference", "Ref No"),)),
            ).id
        with shop.tx() as db:
            warning = earlier_imports(db, plain, run_id=mine)
        assert (warning.loaded_before, warning.earlier) == (True, ())


def test_another_tenants_file_gives_no_warning_and_no_line(
    shop: Shop, database: tuple[str, str]
) -> None:
    data = _file("R-1,1")
    other = Shop(database)
    try:
        with composed(_kind(shop)):
            first = shop.promoted(data)
            shop.atomic(first, data)
            mine, _ = other.trial(data)
            with other.tx() as db:
                warning = earlier_imports(db, other.caller, run_id=mine)
            assert (warning.loaded_before, warning.earlier) == (False, ())
            assert [_shown_id(line) for line in _lines(other, other.caller)] == [mine]
            stranger = other.people.add(RIGHT, SEE_ALL_PERMISSION)
            assert [_shown_id(x) for x in _lines(other, stranger)] == [mine]
            with pytest.raises(ImportRunNotFound), other.tx() as db:
                get_run_rows(db, stranger, run_id=first)
    finally:
        other.engine.dispose()


def test_a_refused_second_start_names_no_run(shop: Shop) -> None:
    data = _file("R-1,1")
    with composed(_kind(shop)):
        first, source = shop.trial(data)
        with shop.tx() as db:
            applied = promote(db, shop.caller, run_id=first, source=source).run.id
        with pytest.raises(PromotionRefused) as again, shop.tx() as db:
            promote(db, shop.caller, run_id=first, source=source)
        assert str(applied) not in str(again.value)
        other = shop.people.add(RIGHT)
        second, second_source = shop.trial(data, caller=other)
        with pytest.raises(FileBeingApplied) as busy, shop.tx() as db:
            promote(db, other, run_id=second, source=second_source)
        assert str(applied) not in str(busy.value)
        assert "cancel" not in str(busy.value)


# ── the run list ────────────────────────────────────────────────────────────


def test_the_list_holds_what_the_reader_may_open(shop: Shop) -> None:
    with composed(_kind(shop, fields=fields(price_right=PRICE_RIGHT))):
        priced = shop.people.add(RIGHT, PRICE_RIGHT)
        mine, _ = shop.upload(_file("R-1,1"), caller=priced)
        theirs, _ = shop.upload(
            _file("R-2,2"), caller=shop.people.add(RIGHT, PRICE_RIGHT)
        )

        def seen(caller: ImportCaller, **options: Any) -> set[uuid.UUID]:
            return {_shown_id(line) for line in _lines(shop, caller, **options)}

        assert seen(priced) == {mine}
        assert seen(priced, kind=KIND) == {mine}
        assert seen(priced, kind="widgets.other") == set()
        assert seen(shop.people.add()) == set()
        supervisor = shop.people.add(RIGHT, PRICE_RIGHT, SEE_ALL_PERMISSION)
        assert seen(supervisor) == {mine, theirs}
        # The field right of a mapped field is needed, as for opening the run.
        assert seen(shop.people.add(RIGHT, SEE_ALL_PERMISSION)) == set()

        def signed_in(**changes: Any) -> ImportCaller:
            def resolve(db: object, tenant_id: uuid.UUID, person_id: uuid.UUID) -> Any:
                return SignedInPerson(
                    id=person_id,
                    tenant_id=shop.tenant_id,
                    display_name="Somebody",
                    email=None,
                    audience="staff",
                    **changes,
                )

            return ImportCaller(shop.tenant_id, priced.person_id, resolve)

        # "Every right" never holds the sensitive see_all.
        everything = signed_in(permissions=frozenset(), all_permissions=True)
        assert seen(everything) == {mine}
        looking = signed_in(permissions=frozenset({RIGHT, PRICE_RIGHT}), read_only=True)
        assert seen(looking) == {mine}
        data = _file("R-3,3")
        checked, _ = shop.trial(data, caller=priced)
        with shop.tx() as db:
            assert get_run_rows(db, looking, run_id=checked).total == 1

        shop.people.rights[supervisor.person_id].discard(SEE_ALL_PERMISSION)
        assert seen(supervisor) == set()
        shop.people.rights[priced.person_id] = {PRICE_RIGHT}
        assert seen(priced) == set()
        unknown = ImportCaller(shop.tenant_id, uuid.uuid4(), shop.people.resolve)
        with pytest.raises(ImportRefused, match="person_refused"):
            seen(unknown)
    with composed():
        assert _lines(shop, shop.caller) == []


def test_one_line_for_a_check_and_its_import(shop: Shop) -> None:
    data = _file("R-1,1")
    with composed(_kind(shop)):
        check, source = shop.trial(data)
        supervisor = shop.people.add(RIGHT, SEE_ALL_PERMISSION)
        with shop.tx() as db:
            applied = promote(db, supervisor, run_id=check, source=source).run.id
        run_atomic_apply(shop.tx, supervisor, run_id=applied, data=data)
        (line,) = _lines(shop, supervisor)
        assert (line.check.id, line.imported.id, line.state) == (
            check,
            applied,
            RunState.FINISHED,
        )
        # The checker sees their own check, and nothing of the other's import.
        (line,) = _lines(shop, shop.caller)
        assert (line.check.id, line.imported, line.state) == (
            check,
            None,
            RunState.IMPORTED,
        )
        with shop.tx() as db:
            assert get_run(db, shop.caller, run_id=check).state == RunState.IMPORTED
        # Whoever imported keeps their import when see_all is taken away.
        shop.people.rights[supervisor.person_id] = {RIGHT}
        (line,) = _lines(shop, supervisor)
        assert (line.check, line.imported.id) == (None, applied)


def test_pages_neither_repeat_nor_miss_nor_run_short(shop: Shop) -> None:
    with composed(_kind(shop)):
        other = shop.people.add(RIGHT)
        mine = set()
        for number in range(5):
            run_id, _ = shop.upload(_file(f"R-{number},1"))
            mine.add(run_id)
            hidden, _ = shop.upload(_file(f"R-{number},2"), caller=other)
            _force(shop, run_id, "created_at = '2026-01-15 12:00:00+00'")
            _force(shop, hidden, "created_at = '2026-01-15 12:00:00+00'")
        newest, _ = shop.upload(_file("R-7,1"))
        mine.add(newest)
        seen: list[uuid.UUID] = []
        sizes = []
        for offset in (0, 2, 4, 6):
            with shop.tx() as db:
                page = list_runs(
                    db,
                    shop.caller,
                    states={RunState.WAITING},
                    limit=2,
                    offset=offset,
                )
            assert page.total == 6
            sizes.append(len(page.lines))
            seen += [_shown_id(line) for line in page.lines]
        assert sizes == [2, 2, 2, 0]
        assert seen[0] == newest
        assert len(seen) == len(set(seen)) == 6 and set(seen) == mine
        for bad in ({"limit": 0}, {"limit": 201}, {"offset": -1}):
            with pytest.raises(ValueError), shop.tx() as db:
                list_runs(db, shop.caller, **bad)


# ── one state function ──────────────────────────────────────────────────────


def test_the_list_filter_and_the_state_of_a_run_agree(shop: Shop) -> None:
    expected: dict[uuid.UUID, RunState] = {}
    with composed(_kind(shop)):
        supervisor = shop.people.add(RIGHT, SEE_ALL_PERMISSION)

        def waiting(row: str) -> uuid.UUID:
            return shop.upload(_file(row))[0]

        expected[waiting("R-1,1")] = RunState.WAITING
        checking = waiting("R-2,1")
        _force(shop, checking, "status = 'running'")
        expected[checking] = RunState.CHECKING
        expected[shop.trial(_file("R-3,1"))[0]] = RunState.READY
        expected[shop.trial(_file("R-4,1", "R-5,x"), ImportMode.GOOD_ROWS)[0]] = (
            RunState.READY
        )
        expected[shop.trial(_file("S-1,1"))[0]] = RunState.NOTHING_TO_SAVE
        expected[shop.trial(_file("R-6,x"), ImportMode.GOOD_ROWS)[0]] = (
            RunState.NOTHING_TO_SAVE
        )
        expected[shop.trial(_file("R-7,x"))[0]] = RunState.REFUSED
        too_long = waiting("R-8,1")
        _force(shop, too_long, "status = 'failed', error_code = 'row_limit_exceeded'")
        expected[too_long] = RunState.REFUSED

        saving = shop.promoted(_file("R-10,1"))
        _force(shop, saving, "status = 'running'")
        expected[saving] = RunState.SAVING
        queued = shop.promoted(_file("R-11,1"))
        expected[queued] = RunState.WAITING
        data = _file("R-12,1")
        done = shop.promoted(data)
        shop.atomic(done, data)
        expected[done] = RunState.FINISHED
        data = _file("R-13,1", "R-9,1")
        partly = shop.promoted(data, ImportMode.GOOD_ROWS)
        shop.chunk(partly, data)
        expected[partly] = RunState.FINISHED_ROWS_LEFT_OUT
        expected[_saved_refused(shop, 2)] = RunState.REFUSED
        cancelled = waiting("R-14,1")
        shop.cancel(cancelled)
        expected[cancelled] = RunState.CANCELLED
        for code, state in (
            ("right_removed", RunState.STOPPED_RIGHT_REMOVED),
            ("worker_failed", RunState.STOPPED),
            ("part_too_slow", RunState.STOPPED),
            ("queue_unavailable", RunState.STOPPED),
            ("person_refused", RunState.STOPPED_RIGHT_REMOVED),
            ("right_missing", RunState.STOPPED_RIGHT_REMOVED),
        ):
            run_id = waiting(f"R-{code},1")
            _force(shop, run_id, f"status = 'failed', error_code = '{code}'")
            expected[run_id] = state
        for status in ("pending", "running"):
            stuck = waiting(f"R-{status},1")
            _force(
                shop,
                stuck,
                f"status = '{status}', updated_at = now() - interval '1 day'",
            )
            expected[stuck] = RunState.NO_PROGRESS
        check, source = shop.trial(_file("R-15,1"))
        with shop.tx() as db:
            theirs = promote(db, supervisor, run_id=check, source=source).run.id
        run_atomic_apply(shop.tx, supervisor, run_id=theirs, data=_file("R-15,1"))
        expected[check] = RunState.IMPORTED

        everything = _lines(shop, shop.caller, limit=200)
        assert {_shown_id(line): line.state for line in everything} == expected
        assert set(expected.values()) == set(RunState)
        for state in RunState:
            found = _lines(shop, shop.caller, states=[state], limit=200)
            assert {_shown_id(line) for line in found} == {
                run_id for run_id, was in expected.items() if was == state
            }, state
        with shop.tx() as db:
            for run_id, state in expected.items():
                assert get_run(db, shop.caller, run_id=run_id).state == state


def test_no_progress_follows_the_setting_and_the_parts(shop: Shop) -> None:
    with composed(_kind(shop)):
        run_id, _ = shop.upload(_file("R-1,1"))
        _force(shop, run_id, "updated_at = now() - interval '30 minutes'")
        shop.setting("no_progress.after_minutes", 60)
        assert _lines(shop, shop.caller)[0].state == RunState.WAITING
    stuck = Shop((shop.url, shop.url))
    try:
        with composed(_kind(stuck)):
            run_id, _, _ = _parts(stuck, _file("R-1,1", "R-2,1"), partition_rows=1)
            _force(
                stuck,
                run_id,
                "status = 'running', updated_at = now() - interval '1 hour'",
            )
            # A part changed lately, so the run is moving.
            assert _lines(stuck, stuck.caller)[0].state == RunState.CHECKING
            _as_superuser(
                stuck.url,
                "UPDATE mod_imports.import_partitions "
                "SET updated_at = now() - interval '1 hour' WHERE run_id = :id",
                id=run_id,
            )
            assert _lines(stuck, stuck.caller)[0].state == RunState.NO_PROGRESS
    finally:
        stuck.engine.dispose()


# ── pages of rows ───────────────────────────────────────────────────────────


def test_rows_come_in_pages_by_outcome_also_for_a_run_in_parts(
    shop: Shop,
) -> None:
    rows = ["R-1,1", "S-2,1", "R-3,x", "R-4,1", "R-5,x", "S-6,1", "R-7,1"]
    with composed(_kind(shop)):
        run_id, _, stored = _parts(shop, _file(*rows), partition_rows=2)
        _settle_all(shop, run_id, stored, dry_run=True)

        def pages(**options: Any) -> tuple[int, list[int]]:
            numbers: list[int] = []
            offset = 0
            while True:
                with shop.tx() as db:
                    page = get_run_rows(
                        db,
                        shop.caller,
                        run_id=run_id,
                        limit=2,
                        offset=offset,
                        **options,
                    )
                if not page.rows:
                    return page.total, numbers
                numbers += [row.row_number for row in page.rows]
                offset += 2

        assert pages() == (7, [1, 2, 3, 4, 5, 6, 7])
        assert pages(outcome=RowStatus.ERROR) == (2, [3, 5])
        assert pages(outcome=RowStatus.SKIPPED) == (2, [2, 6])
        assert pages(outcome=RowStatus.OK) == (3, [1, 4, 7])
        with pytest.raises(ImportRefused), shop.tx() as db:
            get_run_rows(db, shop.people.add(RIGHT), run_id=run_id)


# ── after the reviews of step 3 ─────────────────────────────────────────────


def test_the_id_of_a_check_the_reader_may_not_open_is_left_out(shop: Shop) -> None:
    data = _file("R-1,1")
    with composed(_kind(shop)):
        check, source = shop.trial(data)
        importer = shop.people.add(RIGHT, SEE_ALL_PERMISSION)
        with shop.tx() as db:
            promoted = promote(db, importer, run_id=check, source=source).run
        assert promoted.source_run_id == check
        with shop.tx() as db:
            assert get_run(db, importer, run_id=promoted.id).source_run_id == check
        assert _lines(shop, importer)[0].imported.source_run_id == check
        shop.people.rights[importer.person_id] = {RIGHT}
        with shop.tx() as db:
            assert get_run(db, importer, run_id=promoted.id).source_run_id is None
        (line,) = _lines(shop, importer)
        assert (line.check, line.imported.source_run_id) == (None, None)
        assert _run_row(shop, promoted.id, "source_run_id") == (check,)


def test_a_run_of_a_missing_kind_is_not_found_by_a_stranger(shop: Shop) -> None:
    other_kind = dataclasses.replace(_kind(shop), code="widgets.other")
    with composed(_kind(shop), other_kind):
        kept, source = shop.upload(_file("R-1,1"))
        with shop.tx() as db:
            gone = create_dry_run(
                db, shop.caller, kind="widgets.other", source=source, mapping=MAPPING
            ).id
        assert len(_lines(shop, shop.caller)) == 2
    with composed(_kind(shop)):
        assert [_shown_id(line) for line in _lines(shop, shop.caller)] == [kept]
        stranger = shop.people.add(RIGHT)
        nothing = uuid.uuid4()
        for read in (get_run, get_run_rows, earlier_imports, request_cancel):
            answers = []
            for run_id in (gone, nothing):
                with pytest.raises(ImportRunNotFound) as refused, shop.tx() as db:
                    read(db, stranger, run_id=run_id)
                answers.append(str(refused.value).replace(str(run_id), "?"))
            assert answers[0] == answers[1], read.__name__
            for holder in (shop.caller, shop.people.add(SEE_ALL_PERMISSION)):
                with pytest.raises(UnknownImportKind), shop.tx() as db:
                    read(db, holder, run_id=gone)


def test_the_list_filters_by_when_the_check_was_made(shop: Shop) -> None:
    with composed(_kind(shop)):
        made = {}
        for day in (1, 2, 3):
            run_id, _ = shop.upload(_file(f"R-{day},1"))
            _force(shop, run_id, f"created_at = '2026-12-0{day} 00:00:00+00'")
            made[day] = run_id

        def seen(**options: Any) -> list[uuid.UUID]:
            with shop.tx() as db:
                page = list_runs(db, shop.caller, limit=1, **options)
                found = []
                for offset in range(page.total):
                    (line,) = list_runs(
                        db, shop.caller, limit=1, offset=offset, **options
                    ).lines
                    found.append(_shown_id(line))
            return found

        second = datetime(2026, 12, 2, tzinfo=UTC)
        third = datetime(2026, 12, 3, tzinfo=UTC)
        assert seen(created_from=second) == [made[3], made[2]]
        assert seen(created_before=third) == [made[2], made[1]]
        assert seen(created_from=second, created_before=third) == [made[2]]
        with pytest.raises(ValueError), shop.tx() as db:
            list_runs(db, shop.caller, created_from=datetime(2026, 12, 2))


def test_a_run_and_its_state_are_read_at_one_moment(shop: Shop) -> None:
    with composed(_kind(shop)):
        run_id, _ = shop.upload(_file("R-1,1"))
        with shop.tx() as db:
            held = db.get(ImportRun, run_id)
            assert held.status == "pending"
            # A worker commits in between.
            _force(shop, run_id, "status = 'running'")
            view = get_run(db, shop.caller, run_id=run_id)
        assert (view.status, view.state) == ("running", RunState.CHECKING)


def test_no_progress_starts_at_exactly_the_set_minutes(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    moment = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)

    class Clock(datetime):
        passed = timedelta()

        @classmethod
        def now(cls, tz: Any = None) -> Any:
            return moment + cls.passed

    with composed(_kind(shop)):
        run_id, _ = shop.upload(_file("R-1,1"))
        _force(shop, run_id, "updated_at = '2026-12-25 12:00:00+00'")
        # A second run, long untouched itself, with a part that last moved then.
        parted, _, _ = _parts(shop, _file("R-2,1"), partition_rows=1)
        _force(shop, parted, "updated_at = '2026-12-25 11:00:00+00'")
        _as_superuser(
            shop.url,
            "UPDATE mod_imports.import_partitions "
            "SET updated_at = '2026-12-25 12:00:00+00' WHERE run_id = :id",
            id=parted,
        )
        monkeypatch.setattr("dotmac_imports.reading.datetime", Clock)
        for passed, state in (
            (timedelta(minutes=10, microseconds=-1), RunState.WAITING),
            (timedelta(minutes=10), RunState.NO_PROGRESS),
        ):
            Clock.passed = passed
            found = {_shown_id(x): x.state for x in _lines(shop, shop.caller)}
            assert found == {run_id: state, parted: state}


def test_a_failed_import_is_refused_or_stopped_by_what_failed(shop: Shop) -> None:
    refusing: list[bool] = []

    def whole(context: KindContext, records: Any) -> Sequence[ImportIssue]:
        if refusing:
            return [ImportIssue("closed", "the period is closed")]
        return []

    def broken(context: KindContext, record: ImportRecord) -> Mapping[str, object]:
        raise RuntimeError("made up")

    assert dotmac_imports.WORK_GAVE_UP_CODES == (
        "worker_failed",
        "part_too_slow",
        "queue_unavailable",
    )
    with composed(_kind(shop, check_file=whole)):
        data = _file("R-1,1")
        applied = shop.promoted(data)
        refusing.append(True)
        shop.atomic(applied, data)
        with shop.tx() as db:
            assert get_run(db, shop.caller, run_id=applied).state == RunState.REFUSED
    with composed(_kind(shop, write=broken)):
        data = _file("R-2,1")
        applied = shop.promoted(data)
        with pytest.raises(RuntimeError):
            shop.atomic(applied, data)
        with shop.tx() as db:
            assert get_run(db, shop.caller, run_id=applied).state == RunState.STOPPED


@pytest.mark.parametrize(
    ("first", "second", "kept"),
    [
        # The second reason would be cut inside its code: left out whole.
        ("a" * 480, f"{CODE} holds this", "first: " + "a" * 480),
        # The first leaves no room for its own label: kept whole without it.
        ("a" * 494 + CODE, "short", "a" * 494 + CODE),
    ],
)
def test_joined_reasons_are_never_cut(
    shop: Shop, first: str, second: str, kept: str
) -> None:
    def check(context: KindContext, record: ImportRecord) -> Sequence[ImportIssue]:
        return [ImportIssue("first", first), ImportIssue("second", second)]

    with composed(_kind(shop, check=check, show_reason=None)):
        run_id, _ = shop.trial(_file("R-1,1"))
        with shop.tx() as db:
            (row,) = get_run_outcomes(db, shop.caller, run_id=run_id)
    assert row.error_message == kept


def test_the_list_asks_little_of_the_application(shop: Shop) -> None:
    asked: list[str] = []
    built: list[str] = []

    def rule(code: str) -> Callable[[Any, ImportCaller], Callable[[str], str]]:
        def build(db: Any, reader: ImportCaller) -> Callable[[str], str]:
            built.append(code)
            return lambda reason: reason

        return build

    codes = [KIND, "widgets.second", "widgets.third"]
    priced = _kind(shop, fields=fields(price_right=PRICE_RIGHT))
    kinds = [
        dataclasses.replace(priced, code=code, show_reason=rule(code)) for code in codes
    ]
    with composed(*kinds):
        reader = shop.people.add(RIGHT, PRICE_RIGHT)
        shop.upload(_file("R-1,1"), caller=reader)

        def people(db: object, tenant_id: uuid.UUID, person_id: uuid.UUID) -> Any:
            asked.append("person")
            return shop.people.resolve(db, tenant_id, person_id)

        counting = ImportCaller(shop.tenant_id, reader.person_id, people)
        built.clear()
        assert len(_lines(shop, counting)) == 1
    assert (len(asked), built) == (1, [KIND])


def test_a_refused_cancel_gives_no_advice(shop: Shop) -> None:
    with composed(_kind(shop)):
        check, source = shop.trial(_file("R-1,1"))
        with shop.tx() as db:
            promote(
                db,
                shop.people.add(RIGHT, SEE_ALL_PERMISSION),
                run_id=check,
                source=source,
            )
        with pytest.raises(CancelRefused) as refused, shop.tx() as db:
            request_cancel(db, shop.caller, run_id=check)
    assert "cancel the import" not in str(refused.value)


@contextmanager
def _unflushed(shop: Shop) -> Iterator[Session]:
    """A transaction as the Kernel's sessions are: nothing flushes by itself."""
    with (
        Session(shop.engine, autoflush=False, expire_on_commit=False) as db,
        db.begin(),
    ):
        yield db


def test_a_check_that_reads_the_run_while_saving_loses_no_count(
    shop: Shop,
) -> None:
    def check(context: KindContext, record: ImportRecord) -> Sequence[ImportIssue]:
        get_run(context.db, shop.caller, run_id=context.run_id)
        return []

    data = _file("R-1,1", "R-2,1")
    with composed(_kind(shop, check=check)):
        applied = shop.promoted(data)
        run_atomic_apply(
            lambda: _unflushed(shop), shop.caller, run_id=applied, data=data
        )
        assert _run_row(shop, applied, "total_rows ok_rows") == (2, 2)


@pytest.mark.parametrize("reading", ["get_run", "list_runs"])
def test_a_reading_keeps_the_sessions_waiting_changes(shop: Shop, reading: str) -> None:
    with composed(_kind(shop)):
        run_id, _ = shop.upload(_file("R-1,1"))
        with _unflushed(shop) as db:
            db.get(ImportRun, run_id).file_name = "changed.csv"
            if reading == "get_run":
                view = get_run(db, shop.caller, run_id=run_id)
            else:
                view = list_runs(db, shop.caller).lines[0].check
            assert view.file_name == "changed.csv"
        assert _run_row(shop, run_id, "file_name") == ("changed.csv",)


@pytest.mark.parametrize(
    "command",
    ["assign_work", "give_up_run", "request_cancel", "validate_next_chunk"],
)
def test_a_check_that_calls_the_engine_while_saving_loses_no_count(
    shop: Shop, command: str
) -> None:
    def check(context: KindContext, record: ImportRecord) -> Sequence[ImportIssue]:
        db, run_id = context.db, context.run_id
        # Each reads the run again; what it answers does not matter here.
        try:
            if command == "assign_work":
                assign_work(db, shop.caller, run_id=run_id, work_id=uuid.uuid4())
            elif command == "give_up_run":
                give_up_run(
                    db,
                    tenant_id=shop.tenant_id,
                    run_id=run_id,
                    work_id=uuid.uuid4(),
                    reason=ImportIssue("worker_failed", "not this job"),
                )
            elif command == "request_cancel":
                request_cancel(db, shop.caller, run_id=run_id)
            else:
                validate_next_chunk(db, shop.caller, run_id=run_id, data=b"")
        except ImportsError:
            pass
        return []

    data = _file("R-1,1", "R-2,1")
    with composed(_kind(shop, check=check)):
        applied = shop.promoted(data)
        run_atomic_apply(
            lambda: _unflushed(shop), shop.caller, run_id=applied, data=data
        )
        assert _run_row(shop, applied, "total_rows ok_rows") == (2, 2)
