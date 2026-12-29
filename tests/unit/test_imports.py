"""Behavioural contract for the import run ledger (ADR-0025).

The properties worth naming: a dry run cannot mutate, an apply is provably the
same document its dry run validated, one bad row does not take the batch with
it, and the ledger never learns what a row meant.
"""

from __future__ import annotations

import csv
import hashlib
import io
import subprocess
import sys
import uuid
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import Any

import pytest
from dotmac_imports.contracts import (
    ColumnMapping,
    FieldDeclarationError,
    FieldSet,
    FieldSpec,
    ImportIssue,
    ImportMode,
    ImportRunNotFound,
    MalformedSource,
    PromotionRefused,
    RowRejected,
    RowSkipped,
    RowStatus,
    RunStatus,
    SourceDocument,
    SourceLayout,
    SourceMismatch,
    UnmappedRequiredField,
    normalize_column,
)
from dotmac_imports.kinds import ImportKind, ImportRecord, KindContext
from dotmac_imports.models import (
    ImportCancelRequest,
    ImportPartition,
    ImportRun,
    ImportRunRow,
)
from dotmac_imports.partitioning import iter_csv_partitions
from dotmac_imports.service import (
    apply_next_chunk,
    assign_work,
    create_dry_run,
    get_run,
    get_run_outcomes,
    give_up_run,
    promote,
    run_atomic_apply,
    validate_next_chunk,
)
from dotmac_imports.tabular import (
    apply_mapping,
    auto_map,
    decode,
    decode_csv,
    mapped_rows,
    preview,
    read_csv,
)
from dotmac_kernel.settings_models import DomainSetting
from sqlalchemy import Column, Integer, String, Table, create_engine, event, select
from sqlalchemy.orm import Session

from tests.imports_kit import RIGHT, People, amount_check, composed, make_kind

TENANT = uuid.uuid4()
DEFAULT_DATA = b"Ref No,Amount Paid\nR-1,10\n"
PEOPLE = People(TENANT)
CALLER = PEOPLE.add(RIGHT)


def _source(
    data: bytes = DEFAULT_DATA, *, file_id: uuid.UUID | None = None
) -> SourceDocument:
    return SourceDocument(
        file_id=file_id or uuid.uuid4(),
        checksum_sha256=hashlib.sha256(data).hexdigest(),
    )


def _fields() -> FieldSet:
    return make_kind().fields


# ── fixtures ────────────────────────────────────────────────────────────────


@pytest.fixture
def db() -> Iterator[Session]:
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_imports": None}},
    )

    # pysqlite does not emit BEGIN until it sees DML, which leaves a SAVEPOINT
    # issued outside any transaction. `_apply_one` depends on savepoints, so the
    # documented SQLAlchemy recipe is required for this fixture to exercise the
    # real code path rather than a degraded one.
    @event.listens_for(engine, "connect")
    def _no_implicit_begin(dbapi_connection, _record):  # type: ignore[no-untyped-def]
        dbapi_connection.isolation_level = None

    @event.listens_for(engine, "begin")
    def _explicit_begin(conn):  # type: ignore[no-untyped-def]
        conn.exec_driver_sql("BEGIN")

    ImportRun.__table__.create(engine)
    ImportRunRow.__table__.create(engine)
    ImportPartition.__table__.create(engine)
    ImportCancelRequest.__table__.create(engine)
    DomainSetting.__table__.create(engine)
    _DOMAIN.create(engine)
    with Session(engine) as session:
        yield session


# A stand-in for an importing domain's own table. It exists to prove the module
# never writes one during a dry run.
_DOMAIN = Table(
    "domain_receipts",
    ImportRun.metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("reference", String(40), nullable=False, unique=True),
)


class Writer:
    """Inserts one domain row, and refuses a reference it has already seen."""

    def __init__(self) -> None:
        self.calls = 0

    def __call__(
        self, context: KindContext, record: ImportRecord
    ) -> Mapping[str, object]:
        self.calls += 1
        reference = record.first["reference"]
        exists = context.db.execute(
            select(_DOMAIN.c.id).where(_DOMAIN.c.reference == reference)
        ).scalar_one_or_none()
        if exists is not None:
            raise RowRejected(
                "duplicate_reference", "a receipt with this reference already exists"
            )
        context.db.execute(_DOMAIN.insert().values(reference=reference))
        return {"reference": reference}


def _each_row_its_own(record: ImportRecord) -> str:
    """For tests where the writer, not the identity rule, must see a repeat."""
    return str(record.row_numbers[0])


@contextmanager
def _installed(**changes: Any) -> Iterator[ImportKind]:
    kind = make_kind(**changes)
    with composed(kind):
        yield kind


@pytest.fixture
def writer() -> Iterator[Writer]:
    writer = Writer()
    with _installed(write=writer):
        yield writer


@pytest.fixture(autouse=True)
def _default_kind() -> Iterator[None]:
    with _installed(write=Writer()):
        yield


def _domain_rows(db: Session) -> list[str]:
    return list(db.execute(select(_DOMAIN.c.reference)).scalars())


def _rows(db: Session, run: ImportRun) -> list[ImportRunRow]:
    return list(
        db.execute(
            select(ImportRunRow)
            .where(ImportRunRow.run_id == run.id)
            .order_by(ImportRunRow.row_number)
        ).scalars()
    )


def _validate_all(
    db: Session,
    run: ImportRun,
    data: bytes,
    *,
    chunk_size: int = 200,
) -> ImportRun:
    while True:
        progress = validate_next_chunk(
            db, CALLER, run_id=run.id, data=data, chunk_size=chunk_size
        )
        db.commit()
        if progress.is_complete:
            return get_run(db, CALLER, run_id=run.id)


@contextmanager
def _committed(db: Session) -> Iterator[Session]:
    try:
        yield db
    except BaseException:
        db.rollback()
        raise
    db.commit()


def _apply_all(db: Session, run: ImportRun, data: bytes) -> ImportRun:
    """Apply in whichever mode the run has, committing as a worker does."""
    run_id = run.id
    db.commit()
    if run.mode == ImportMode.ALL_OR_NOTHING:
        run_atomic_apply(lambda: _committed(db), CALLER, run_id=run_id, data=data)
    else:
        while not apply_next_chunk(db, CALLER, run_id=run_id, data=data).is_complete:
            db.commit()
        db.commit()
    return get_run(db, CALLER, run_id=run_id)


# ── field declarations are the domain's vocabulary ──────────────────────────


def test_a_field_set_refuses_an_alias_two_fields_both_claim() -> None:
    """An ambiguous alias would map a column to whichever field was declared
    first — a silent, order-dependent answer."""
    with pytest.raises(FieldDeclarationError, match="claimed by both"):
        FieldSet(
            (
                FieldSpec("amount", aliases=frozenset({"Total"})),
                FieldSpec("gross", aliases=frozenset({"total"})),
            )
        )


def test_a_field_set_refuses_duplicate_names() -> None:
    with pytest.raises(FieldDeclarationError, match="duplicate field name"):
        FieldSet((FieldSpec("amount"), FieldSpec("amount")))


def test_headings_are_compared_in_normalised_form() -> None:
    assert normalize_column(" GL Account Name ") == "gl_account_name"
    assert normalize_column("Ref-No.") == "ref_no"


def test_a_column_mapping_refuses_to_map_one_field_twice() -> None:
    with pytest.raises(FieldDeclarationError, match="mapped twice"):
        ColumnMapping((("amount", "A"), ("amount", "B")))


# ── decoding ────────────────────────────────────────────────────────────────


def test_csv_decodes_to_strings_and_skips_blank_lines() -> None:
    columns, rows = decode_csv(b"Ref No,Amount Paid\nR-1,1200\n\nR-2,0900\n")
    assert columns == ("Ref No", "Amount Paid")
    assert rows == (
        {"Ref No": "R-1", "Amount Paid": "1200"},
        {"Ref No": "R-2", "Amount Paid": "0900"},
    )
    # Not coerced: "0900" is an account code to one domain and a number to
    # another, and only the domain can tell which.
    assert rows[1]["Amount Paid"] == "0900"


def test_a_utf8_bom_does_not_become_part_of_the_first_heading() -> None:
    """Excel writes one. Left in place it makes column one match nothing, and
    the failure looks like a mapping mistake rather than an encoding one."""
    columns, _ = decode_csv("﻿Ref No,Amount Paid\nR-1,5\n".encode())
    assert columns[0] == "Ref No"


def test_two_headings_that_normalise_alike_are_refused() -> None:
    with pytest.raises(MalformedSource, match="duplicate heading"):
        decode_csv(b"Ref No,ref_no\nR-1,R-1\n")


def _both_readers(data: bytes, delimiter: str = ",") -> list:
    """The rows as the whole-file reader and the large-file reader see them."""
    source = SourceDocument(
        file_id=uuid.uuid4(),
        checksum_sha256=hashlib.sha256(data).hexdigest(),
        delimiter=delimiter,
    )
    return [
        lambda: list(decode(data, source=source)[1]),
        lambda: [
            row
            for part in iter_csv_partitions(
                source, open_source=lambda: io.BytesIO(data), partition_rows=1
            )
            for row in decode_csv(part.data, delimiter=delimiter)[1]
        ],
    ]


@pytest.mark.parametrize(
    ("data", "line"),
    [
        (b'Name,Phone\nZed,1\nAcme,"123\nBeta,456\n', 3),
        (b'Name,Phone\n"two\nlines",1\nAcme,"123\nBeta,456\n', 4),
        (b'Name,Phone\nAcme,"123\nBeta,"456"\n', 2),
        (b'Name,Phone\nAcme,"123"4\n', 2),
        (b'"Name,Phone\nAcme,123\n', 1),
        (b'Name,Phone\nZed,1\nAcme,"123\n', 3),
        (b'Name,Phone\nZed,1\nAcme,"123', 3),
        (b'Name,Phone\r\nZed,1\r\nAcme,"123\r\nBeta,456\r\n', 3),
        (b'Name,Phone\r\n"two\r\nlines",1\r\nAcme,"123\r\nBeta,4\r\n', 4),
    ],
)
@pytest.mark.parametrize("reader", [0, 1])
def test_a_quote_that_does_not_close_never_swallows_rows(data, line, reader) -> None:
    with pytest.raises(MalformedSource, match=f"line {line} .*quotation marks"):
        _both_readers(data)[reader]()


@pytest.mark.parametrize("reader", [0, 1])
def test_quotes_are_checked_with_another_separator_too(reader) -> None:
    good = b'Name;Phone\r\n"Acme; Best";1,5\r\n'
    assert _both_readers(good, ";")[reader]() == [
        {"Name": "Acme; Best", "Phone": "1,5"}
    ]
    with pytest.raises(MalformedSource, match="line 3 .*quotation marks"):
        _both_readers(good + b'Beta;"123\r\nZed;4\r\n', ";")[reader]()


@pytest.mark.parametrize("reader", [0, 1])
def test_ordinary_quotes_are_read_as_written(reader) -> None:
    data = b'Name,Note\n"Acme, ""Best""","two\nlines"\nThe "Old" Shop,6" pipe\n'
    assert _both_readers(data)[reader]() == [
        {"Name": 'Acme, "Best"', "Note": "two\nlines"},
        {"Name": 'The "Old" Shop', "Note": '6" pipe'},
    ]


def test_the_large_file_reader_names_both_headings_that_mean_the_same() -> None:
    with pytest.raises(MalformedSource, match='"Status" and "STATUS"'):
        _both_readers(b"Status,STATUS\na,b\n")[1]()


def test_read_csv_gives_the_line_each_row_starts_on() -> None:
    data = b'\xef\xbb\xbfDate,Note\r\n1 May,"two\r\nlines"\r\n,\r\n2 May, x \r\n'
    table = read_csv(data)
    assert table.columns == ("Date", "Note")
    assert [(row.line, row.values) for row in table.rows] == [
        (2, {"Date": "1 May", "Note": "two\r\nlines"}),
        (5, {"Date": "2 May", "Note": "x"}),
    ]
    assert read_csv(data.decode("utf-8-sig")) == table
    assert read_csv(data.decode("utf-8")) == table


@pytest.mark.parametrize("separator", [",", ";", "\t", "|"])
def test_read_csv_finds_the_separator(separator) -> None:
    text = f'"Date, value; or | day"{separator}Amount{separator}Note\n1{separator}2\n'
    table = read_csv(text)
    assert table.delimiter == separator
    assert table.columns == ("Date, value; or | day", "Amount", "Note")
    assert read_csv("Only\n1\n").delimiter == ","


@pytest.mark.parametrize(
    ("text", "said"),
    [
        ("Date;Amount, NGN\n25/12/26;123,45\n", "more than one way"),
        ('Date,"Amount\n1,2\n', "line 1 .*quotation marks"),
        ('Date,"Amount; NGN\n1,2\n', "line 1 .*quotation marks"),
    ],
)
def test_read_csv_never_guesses_the_separator(text, said) -> None:
    with pytest.raises(MalformedSource, match=said):
        read_csv(text)


def test_a_heading_that_is_too_long_does_not_choose_the_separator() -> None:
    previous = csv.field_size_limit(8)
    try:
        with pytest.raises(MalformedSource, match="line 1 .*field limit"):
            read_csv("D;Amount, NGN\n1;123,45\n")
    finally:
        csv.field_size_limit(previous)


def test_read_csv_leaves_no_value_out() -> None:
    assert read_csv("Date,Amount,\n1 May,5,\n").rows[0].values == {
        "Date": "1 May",
        "Amount": "5",
    }
    assert len(read_csv("Date,Amount\n1 May,5,,\n").rows) == 1
    with pytest.raises(MalformedSource, match="line 3 .*without a heading"):
        read_csv("Date,Amount,\n1 May,5,\n2 May,6,DR\n")
    with pytest.raises(MalformedSource, match="line 2 .*more cells"):
        read_csv("Date,Amount\n1 May,5,DR\n")
    with pytest.raises(MalformedSource, match="must be positive"):
        read_csv("Date,Amount\n1 May,5\n", max_rows=0)


@pytest.mark.parametrize("data", [b"Caf\xe9,Phone\nAcme,1\n", b"Name\nCaf\xe9\n"])
@pytest.mark.parametrize("reader", [0, 1])
def test_a_file_in_another_encoding_is_refused_by_both_readers(data, reader) -> None:
    with pytest.raises(MalformedSource, match="decode"):
        _both_readers(data)[reader]()


@pytest.mark.parametrize("delimiter", [None, ";"])
def test_read_csv_refuses_what_an_import_refuses(delimiter) -> None:
    with pytest.raises(MalformedSource, match="line 3 .*quotation marks"):
        read_csv(b'Date;Amount\n1;2\n"3;4\n5;6\n', delimiter=delimiter)
    with pytest.raises(MalformedSource, match="row ceiling"):
        read_csv(b"Date;Amount\n1;2\n3;4\n", delimiter=delimiter, max_rows=1)
    with pytest.raises(MalformedSource, match="cannot decode"):
        read_csv(b"Date;Amount\n\xff;2\n", delimiter=delimiter)


def test_a_short_row_pads_rather_than_shifting_later_columns() -> None:
    _, rows = decode_csv(b"a,b,c\n1,2\n")
    assert rows == ({"a": "1", "b": "2", "c": ""},)


def test_a_row_wider_than_its_header_is_refused_not_truncated() -> None:
    """An extra cell is source data. Silently dropping it would validate and
    apply a different document from the one the operator uploaded."""
    with pytest.raises(MalformedSource, match=r"row 2 has 3 cells.*2 headings"):
        decode_csv(b"a,b\n1,2,3\n")


def test_a_document_with_no_header_is_refused() -> None:
    with pytest.raises(MalformedSource, match="no header row"):
        decode_csv(b"")


def test_the_row_ceiling_refuses_rather_than_truncating() -> None:
    payload = b"a\n" + b"x\n" * 5
    with pytest.raises(MalformedSource, match="row ceiling"):
        decode_csv(payload, max_rows=3)


def test_only_csv_has_a_decoder_in_this_release() -> None:
    """XLSX is declarable so a run records its true layout; decoding it ships
    with the adopter that brings the library and its parity tests."""
    source = SourceDocument(
        file_id=uuid.uuid4(),
        checksum_sha256=hashlib.sha256(b"PK\x03\x04").hexdigest(),
        layout=SourceLayout.XLSX,
    )
    with pytest.raises(MalformedSource, match="no decoder"):
        decode(b"PK\x03\x04", source=source)


def test_a_source_digest_must_be_a_sha256() -> None:
    with pytest.raises(MalformedSource, match="64 lowercase hex"):
        SourceDocument(file_id=uuid.uuid4(), checksum_sha256="deadbeef")


# ── mapping and preview ─────────────────────────────────────────────────────


def test_auto_map_resolves_aliases_and_leaves_extra_columns_alone() -> None:
    columns = ("Ref No", "Amount Paid", "Posted By")
    mapping = auto_map(columns, _fields())
    assert mapping.as_dict() == {"reference": "Ref No", "amount": "Amount Paid"}


def test_preview_reports_what_is_missing_instead_of_refusing() -> None:
    """The operator's next action is to fix the mapping, and a bare refusal
    makes that guesswork."""
    columns, rows = decode_csv(b"Ref No,Posted By\nR-1,ada\n")
    plan = preview(columns, rows, _fields())
    assert plan.missing_required_fields == ("amount",)
    assert plan.unmapped_columns == ("Posted By",)
    assert not plan.is_mappable


def test_preview_refuses_a_mapping_naming_a_column_the_document_lacks() -> None:
    columns, rows = decode_csv(b"Ref No,Amount Paid\nR-1,5\n")
    with pytest.raises(UnmappedRequiredField, match="does not have"):
        preview(
            columns,
            rows,
            _fields(),
            mapping=ColumnMapping((("reference", "Nope"),)),
        )


def test_a_missing_required_field_is_reported_once_not_once_per_row() -> None:
    columns, rows = decode_csv(b"Ref No\nR-1\nR-2\nR-3\n")
    with pytest.raises(UnmappedRequiredField, match=r"\['amount'\]"):
        list(mapped_rows(rows, auto_map(columns, _fields()), _fields()))


def test_apply_mapping_projects_onto_declared_field_names() -> None:
    assert apply_mapping(
        {"Ref No": "R-1"}, ColumnMapping((("reference", "Ref No"),))
    ) == {"reference": "R-1"}


# ── the dry run ─────────────────────────────────────────────────────────────


def _dry_run(
    db: Session,
    source: SourceDocument | None = None,
    mode: ImportMode = ImportMode.ALL_OR_NOTHING,
) -> ImportRun:
    return create_dry_run(
        db,
        CALLER,
        kind="widgets.receipts",
        source=source or _source(),
        mapping=ColumnMapping((("amount", "Amount Paid"), ("reference", "Ref No"))),
        mode=mode,
    )


def test_a_dry_run_records_every_row_and_changes_no_domain_state(
    db: Session,
) -> None:
    data = b"Ref No,Amount Paid\nR-1,10\nR-2,twelve\n"
    run = _dry_run(db, _source(data))
    run = _validate_all(db, run, data)

    assert run.status == RunStatus.DRY_RUN_READY
    assert (run.total_rows, run.ok_rows, run.failed_rows) == (2, 1, 1)
    outcomes = [
        (row.status, row.error_code, row.error_message) for row in _rows(db, run)
    ]
    assert outcomes[0] == (RowStatus.OK, None, None)
    assert outcomes[1] == (RowStatus.ERROR, "invalid_amount", "amount is not a number")
    assert _domain_rows(db) == []


def test_a_typed_skip_is_preserved_through_validation_and_apply(db: Session) -> None:
    """ERP's first adopter legitimately treats an existing customer as a
    skipped row. Losing that distinction would either block promotion or count
    a row the domain did not write as successfully applied."""
    data = b"Ref No,Amount Paid\nR-1,10\nR-2,20\n"
    source = _source(data)

    def skips_second(context, record):  # type: ignore[no-untyped-def]
        if record.first["reference"] == "R-2":
            raise RowSkipped(
                "duplicate_reference",
                "an existing domain record already owns this reference",
            )
        return amount_check(context, record)

    writer = Writer()
    with _installed(check=skips_second, write=writer):
        validated = _validate_all(db, _dry_run(db, source), data)
        assert (validated.ok_rows, validated.failed_rows, validated.skipped_rows) == (
            1,
            0,
            1,
        )
        assert [row.status for row in _rows(db, validated)] == [
            RowStatus.OK,
            RowStatus.SKIPPED,
        ]
        applied = promote(db, CALLER, run_id=validated.id, source=source).run
        restored = _apply_all(db, applied, data)

    assert (restored.ok_rows, restored.failed_rows, restored.skipped_rows) == (1, 0, 1)
    assert writer.calls == 1
    assert _domain_rows(db) == ["R-1"]


def test_the_ledger_fingerprints_a_row_without_persisting_its_values(
    db: Session,
) -> None:
    data = b"Ref No,Amount Paid,note\nPRIVATE-REF,10,customer secret\n"
    run = _dry_run(db, _source(data))
    run = _validate_all(db, run, data)

    outcome = _rows(db, run)[0]
    assert len(outcome.row_fingerprint_sha256) == 64
    assert "PRIVATE-REF" not in repr(outcome)
    assert "customer secret" not in repr(outcome)


def test_run_outcomes_are_tenant_scoped_detached_safe_projections(
    db: Session,
) -> None:
    data = b"Ref No,Amount Paid\nPRIVATE-REF,10\nR-2,twelve\n"
    run = _dry_run(db, _source(data))
    run = _validate_all(db, run, data)

    outcomes = get_run_outcomes(db, CALLER, run_id=run.id)

    assert [(item.row_number, item.status, item.error_code) for item in outcomes] == [
        (1, RowStatus.OK, None),
        (2, RowStatus.ERROR, "invalid_amount"),
    ]
    assert all(len(item.row_fingerprint_sha256) == 64 for item in outcomes)
    assert "PRIVATE-REF" not in repr(outcomes)
    assert all(not isinstance(item, ImportRunRow) for item in outcomes)

    stranger = People(uuid.uuid4()).add(RIGHT)
    with pytest.raises(ImportRunNotFound):
        get_run_outcomes(db, stranger, run_id=run.id)


def test_validation_rejects_untyped_error_text_instead_of_persisting_it(
    db: Session,
) -> None:
    def unsafe(context, record):  # type: ignore[no-untyped-def]
        return [f"bad secret value {record.first['reference']}"]

    data = b"Ref No,Amount Paid\nPRIVATE-REF,10\n"
    run = _dry_run(db, _source(data))
    with _installed(check=unsafe), pytest.raises(TypeError, match="ImportIssue"):
        validate_next_chunk(db, CALLER, run_id=run.id, data=data)

    assert _rows(db, run) == []


def test_validate_next_chunk_cannot_be_handed_a_writer(db: Session) -> None:
    """The structural half of ADR-0025 § 2, asserted behaviourally."""
    run = _dry_run(db)
    with pytest.raises(TypeError, match="writer"):
        validate_next_chunk(  # type: ignore[call-arg]
            db, CALLER, run_id=run.id, data=DEFAULT_DATA, writer=Writer()
        )
    assert not hasattr(make_kind().checking(), "write")


def test_a_completed_validation_redelivery_is_idempotent(db: Session) -> None:
    run = _dry_run(db)
    completed = _validate_all(db, run, DEFAULT_DATA)
    before = [(row.id, row.row_fingerprint_sha256) for row in _rows(db, completed)]

    progress = validate_next_chunk(db, CALLER, run_id=completed.id, data=DEFAULT_DATA)

    assert progress.is_complete
    replayed = [(row.id, row.row_fingerprint_sha256) for row in _rows(db, completed)]
    assert replayed == before


def test_validation_resumes_from_the_committed_checkpoint(
    db: Session,
) -> None:
    data = b"Ref No,Amount Paid\nR-0,1\nR-1,1\nR-2,1\nR-3,1\nR-4,1\n"
    run = _dry_run(db, _source(data))
    first = validate_next_chunk(db, CALLER, run_id=run.id, data=data, chunk_size=2)
    assert (first.processed, first.status, first.is_complete) == (
        2,
        RunStatus.RUNNING,
        False,
    )
    run_id = run.id
    db.commit()

    with Session(db.get_bind()) as resumed:
        second = validate_next_chunk(
            resumed, CALLER, run_id=run_id, data=data, chunk_size=2
        )
        assert second.processed == 4
        resumed.commit()
        final = validate_next_chunk(
            resumed, CALLER, run_id=run_id, data=data, chunk_size=2
        )
        assert (final.processed, final.status, final.is_complete) == (
            5,
            RunStatus.DRY_RUN_READY,
            True,
        )
        resumed.commit()

    restored = get_run(db, CALLER, run_id=run_id)
    assert (restored.total_rows, restored.ok_rows) == (5, 5)
    assert [row.row_number for row in _rows(db, restored)] == [1, 2, 3, 4, 5]


# ── promotion ───────────────────────────────────────────────────────────────


def _validated(
    db: Session, source: SourceDocument, data: bytes = DEFAULT_DATA
) -> ImportRun:
    run = _dry_run(db, source)
    return _validate_all(db, run, data)


def test_promotion_creates_an_apply_run_bound_to_its_source(db: Session) -> None:
    source = _source()
    validated = _validated(db, source)
    applied = promote(db, CALLER, run_id=validated.id, source=source).run

    assert applied.dry_run is False
    assert applied.source_run_id == validated.id
    assert applied.status == RunStatus.PENDING
    assert applied.source_checksum_sha256 == validated.source_checksum_sha256


def test_a_run_cannot_be_applied_twice(db: Session) -> None:
    source = _source()
    validated = _validated(db, source)
    promote(db, CALLER, run_id=validated.id, source=source)
    with pytest.raises(PromotionRefused, match="already applied"):
        promote(db, CALLER, run_id=validated.id, source=source)


def test_an_apply_must_read_the_bytes_its_dry_run_validated(db: Session) -> None:
    """Sub compared the whole stored payload for equality, which was only
    possible because it kept the payload in a column. The digest is the same
    guarantee against bytes `dotmac-files` already hashed."""
    source = _source()
    validated = _validated(db, source)
    other_source = _source(b"Ref No,Amount Paid\nR-9,900\n", file_id=source.file_id)
    with pytest.raises(SourceMismatch):
        promote(db, CALLER, run_id=validated.id, source=other_source)


def test_an_unvalidated_run_cannot_be_promoted(db: Session) -> None:
    source = _source()
    run = _dry_run(db, source)
    with pytest.raises(PromotionRefused, match="only a validated dry run"):
        promote(db, CALLER, run_id=run.id, source=source)


def test_a_run_with_failed_rows_cannot_be_promoted(db: Session) -> None:
    data = b"Ref No,Amount Paid\nR-1,nope\n"
    source = _source(data)
    run = _dry_run(db, source)
    run = _validate_all(db, run, data)
    with pytest.raises(PromotionRefused, match="failed row"):
        promote(db, CALLER, run_id=run.id, source=source)


def test_another_tenants_run_is_not_found(db: Session) -> None:
    validated = _validated(db, _source())
    with pytest.raises(ImportRunNotFound):
        get_run(db, People(uuid.uuid4()).add(RIGHT), run_id=validated.id)


# ── the apply ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize("mode", list(ImportMode))
def test_apply_mutates_the_domain_and_records_its_opaque_result(
    db: Session, mode: ImportMode
) -> None:
    source = _source()
    validated = _validate_all(db, _dry_run(db, source, mode), DEFAULT_DATA)
    applied = promote(db, CALLER, run_id=validated.id, source=source).run
    applied = _apply_all(db, applied, DEFAULT_DATA)

    assert applied.status == RunStatus.COMPLETED
    assert applied.file_claimed is False
    assert _domain_rows(db) == ["R-1"]
    row = _rows(db, applied)[0]
    assert row.status == RowStatus.OK
    assert row.result == {"reference": "R-1"}


_TWICE = b"Ref No,Amount Paid\nR-1,1\nR-1,2\nR-2,3\n"


def test_in_good_rows_one_refused_record_does_not_take_the_batch(
    db: Session,
) -> None:
    source = _source(_TWICE)
    with _installed(write=Writer(), identity=_each_row_its_own):
        run = _dry_run(db, source, ImportMode.GOOD_ROWS)
        validated = _validate_all(db, run, _TWICE)
        applied = promote(db, CALLER, run_id=validated.id, source=source).run
        applied = _apply_all(db, applied, _TWICE)

    assert applied.status == RunStatus.COMPLETED_WITH_ERRORS
    assert (applied.ok_rows, applied.failed_rows) == (2, 1)
    assert _domain_rows(db) == ["R-1", "R-2"]
    assert [row.status for row in _rows(db, applied)] == [
        RowStatus.OK,
        RowStatus.ERROR,
        RowStatus.OK,
    ]
    duplicate = _rows(db, applied)[1]
    assert duplicate.error_code == "duplicate_reference"
    assert duplicate.error_message == "a receipt with this reference already exists"


def test_all_or_nothing_one_refused_record_saves_nothing(db: Session) -> None:
    source = _source(_TWICE)
    with _installed(write=Writer(), identity=_each_row_its_own):
        validated = _validate_all(db, _dry_run(db, source), _TWICE)
        applied = promote(db, CALLER, run_id=validated.id, source=source).run
        applied = _apply_all(db, applied, _TWICE)

    assert applied.status == RunStatus.FAILED
    assert (applied.error_row, applied.error_code) == (3, "duplicate_reference")
    assert (applied.ok_rows, applied.failed_rows) == (0, 1)
    assert _domain_rows(db) == []
    assert [(row.row_number, row.status) for row in _rows(db, applied)] == [
        (2, RowStatus.ERROR)
    ]


@pytest.mark.parametrize(
    ("mode", "ended"),
    (
        (ImportMode.ALL_OR_NOTHING, RunStatus.FAILED),
        (ImportMode.GOOD_ROWS, RunStatus.COMPLETED_WITH_ERRORS),
    ),
)
def test_a_record_the_domain_now_rejects_is_an_error_not_a_silent_write(
    db: Session, mode: ImportMode, ended: RunStatus
) -> None:
    """Apply re-validates. The dry run proved the document was acceptable then;
    a domain's answer can legitimately have changed since."""
    apply_data = b"Ref No,Amount Paid\nR-1,not-a-number\n"
    source = _source(apply_data)
    writer = Writer()
    with _installed(check=lambda context, record: (), write=writer):
        validated = _validate_all(db, _dry_run(db, source, mode), apply_data)
    with _installed(write=writer):
        applied = promote(db, CALLER, run_id=validated.id, source=source).run
        applied = _apply_all(db, applied, apply_data)
    assert writer.calls == 0
    assert _domain_rows(db) == []
    assert (applied.status, applied.failed_rows) == (ended, 1)


def test_apply_reverifies_raw_bytes_at_its_own_entry_point(db: Session) -> None:
    """Promotion alone is insufficient: rows used by apply must come from the
    exact bytes that validation hashed, not an arbitrary caller sequence."""
    source = _source()
    writer = Writer()
    with _installed(write=writer):
        validated = _validated(db, source)
        applied = promote(db, CALLER, run_id=validated.id, source=source).run
        with pytest.raises(SourceMismatch, match="bytes digest"):
            _apply_all(db, applied, b"Ref No,Amount Paid\nR-OTHER,999\n")

    assert writer.calls == 0
    assert _domain_rows(db) == []
    assert _rows(db, applied) == []


def test_good_rows_resume_and_completed_redelivery_does_not_repeat_effects(
    db: Session,
) -> None:
    data = b"Ref No,Amount Paid\nR-1,1\nR-2,2\nR-3,3\n"
    source = _source(data)
    writer = Writer()
    with _installed(write=writer):
        run = _dry_run(db, source, ImportMode.GOOD_ROWS)
        validated = _validate_all(db, run, data)
        applied_id = promote(db, CALLER, run_id=validated.id, source=source).run.id
        db.commit()

        first = apply_next_chunk(db, CALLER, run_id=applied_id, data=data, chunk_size=1)
        assert (first.processed, first.status) == (1, RunStatus.RUNNING)
        db.commit()

        with Session(db.get_bind()) as resumed:
            second = apply_next_chunk(
                resumed, CALLER, run_id=applied_id, data=data, chunk_size=2
            )
            assert (second.processed, second.status) == (3, RunStatus.COMPLETED)
            resumed.commit()
            replay = apply_next_chunk(
                resumed, CALLER, run_id=applied_id, data=data, chunk_size=2
            )
            assert replay.is_complete
            assert writer.calls == 3

    assert _domain_rows(db) == ["R-1", "R-2", "R-3"]


@pytest.mark.parametrize(
    ("mode", "status", "code"),
    (
        (ImportMode.ALL_OR_NOTHING, RunStatus.FAILED, "unexpected_error"),
        (ImportMode.GOOD_ROWS, RunStatus.PENDING, None),
    ),
)
def test_an_unexpected_writer_exception_is_never_stored_as_text(
    db: Session, mode: ImportMode, status: RunStatus, code: str | None
) -> None:
    def broken(context, record):  # type: ignore[no-untyped-def]
        raise RuntimeError(f"database password beside {record.first['reference']}")

    source = _source()
    with _installed(write=broken):
        run = _dry_run(db, source, mode)
        validated = _validate_all(db, run, DEFAULT_DATA)
        applied = promote(db, CALLER, run_id=validated.id, source=source).run
        applied_id = applied.id
        with pytest.raises(RuntimeError, match="database password"):
            _apply_all(db, applied, DEFAULT_DATA)
        db.rollback()

        restored = get_run(db, CALLER, run_id=applied_id)
    assert (restored.status, restored.error_code) == (status, code)
    assert "password" not in (restored.error_message or "")
    assert _rows(db, restored) == []
    assert _domain_rows(db) == []


def test_a_whole_run_failure_records_only_typed_safe_detail(db: Session) -> None:
    run = _dry_run(db)
    work = uuid.uuid4()
    assert assign_work(db, CALLER, run_id=run.id, work_id=work)
    assert give_up_run(
        db,
        tenant_id=TENANT,
        run_id=run.id,
        work_id=work,
        reason=ImportIssue("source_missing", "source object is missing"),
    )
    failed = get_run(db, CALLER, run_id=run.id)
    assert failed.status == RunStatus.FAILED
    assert failed.error_code == "source_missing"
    assert failed.error_message == "source object is missing"
    assert _rows(db, failed) == []


def test_offering_an_import_does_not_load_the_kernels_publishing_kit() -> None:
    code = (
        "import sys, dotmac_imports; "
        "sys.exit('dotmac_kernel.resource_api' in sys.modules)"
    )
    assert subprocess.run([sys.executable, "-c", code]).returncode == 0  # noqa: S603
