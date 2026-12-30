"""``export_dataset``: a data object, a layout and a file type through the one
gate: both rights, every field's right, one snapshot, types, file kinds, read
back, limit, count and audit."""

from __future__ import annotations

import contextlib
import csv
import hashlib
import io
import uuid
import zipfile
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from xml.etree import ElementTree

import dotmac_kernel.dataset_export as made
import dotmac_kernel.list_export as road
import pytest
from dotmac_imports.contracts import FieldDeclarationError, FieldSpec
from dotmac_kernel import contributions
from dotmac_kernel.audit import AuditEvent
from dotmac_kernel.contributions import ContributionError, ContributionRegistry
from dotmac_kernel.dataset_export import (
    ExportLayout,
    ExportPart,
    LayoutColumn,
    export_dataset,
)
from dotmac_kernel.datasets import (
    LOAD,
    ColumnType,
    Dataset,
    DatasetPage,
    FileFeed,
    FileKind,
    LinesOf,
    RelatedColumns,
    SourceColumn,
    SourceFilter,
    Use,
)
from dotmac_kernel.lists import ListSpecError, _check_column_sources
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.web_surfaces import LocalizedText
from dotmac_kernel.wording import ColumnCatalogueSpec, ColumnSpec, WordingError
from sqlalchemy import select

from tests.unit import test_lists_contract as base
from tests.unit.test_export_road import set_limit

_restore = base._restore_the_spec_registry
_record = base._record_exports
REAL_RECORD = road.record_export

ROWS = [
    {
        "id": "1",
        "account": "0001234567",
        "amount": Decimal("1500.5"),
        "bank": "057",
        "name": "=Ada",
        "due": date(2026, 12, 24),
        "note": "secret",
    },
    {
        "id": "2",
        "account": "0007654321",
        "amount": Decimal("20"),
        "bank": "011",
        "name": "Bode",
        "due": date(2026, 12, 31),
        "note": "",
    },
]
RIGHTS = frozenset({"pay.read", "pay.export", "pay.note"})


class Reader:
    def __init__(self, rows=ROWS, counted=None, per_page=1):
        self.rows, self.counted, self.per_page = list(rows), counted, per_page
        self.queries = []

    def count(self, db, scope, query):
        return len(self.rows) if self.counted is None else self.counted

    def page(self, db, scope, query):
        self.queries.append(query)
        start = int(query.after or 0)
        stop = start + self.per_page
        rows = [r for r in self.rows if not query.ids or r["id"] in query.ids]
        return DatasetPage(
            [{k: r[k] for k in query.columns} for r in rows[start:stop]],
            str(stop) if stop < len(rows) else None,
        )


def data(reader=None, **kw) -> Dataset:
    given = {
        "code": "pay.payments",
        "label": "Payments",
        "columns": (
            SourceColumn("id", example="1"),
            SourceColumn("account", label="Account", example="0000000000"),
            SourceColumn("amount", ColumnType.MONEY, "Amount", example=Decimal("1")),
            SourceColumn("bank", label="Bank", example="000"),
            SourceColumn("name", label="Name", example="A Person"),
            SourceColumn("due", ColumnType.DATE, "Due", example=date(2000, 1, 1)),
            SourceColumn("note", label="Note", permission="pay.note", example="x"),
        ),
        "permission": "pay.read",
        "export_permission": "pay.export",
        "order": ("id",),
        "key": "id",
        "reader": reader or Reader(),
    }
    given.update(kw)
    return Dataset(**given)


def column(name, heading=None, **kw) -> LayoutColumn:
    return LayoutColumn(heading or name, (name,), **kw)


KEYS = (column("account"), column("amount"), column("bank"))


def layout(file_type="csv", columns=(*KEYS, column("name")), **kw) -> ExportLayout:
    kw.setdefault("data", "pay.payments")
    return ExportLayout("pay.zenith", 3, file_type=file_type, columns=columns, **kw)


BANK = FileKind(
    "bank_payments",
    (
        SourceColumn("payee_account", example="0000000000"),
        SourceColumn("amount", ColumnType.MONEY, example=Decimal("1")),
        SourceColumn("bank_code", example="000"),
        SourceColumn("payee", example="A Person"),
    ),
    exact=("payee_account", "amount", "bank_code"),
)
FEED = FileFeed(
    "bank_payments",
    "pay.payments",
    {
        "payee_account": "account",
        "amount": "amount",
        "bank_code": "bank",
        "payee": "name",
    },
)
PAYEE = (column("payee_account"), column("amount"), column("bank_code"))


def bank(file_type="csv", columns=(*PAYEE, column("payee")), **kw) -> ExportLayout:
    return layout(file_type, columns, data="bank_payments", **kw)


@pytest.fixture(autouse=True)
def _installed_feeds(monkeypatch):
    monkeypatch.setattr(contributions, "_feeds", ((BANK, FEED), (BANK, SALARY_FEED)))


def take(db, tenant, dataset=None, perms=RIGHTS, snapshot=None, **kw):
    kw.setdefault("file_type", "csv")
    return export_dataset(
        base._ctx(db, tenant, perms=perms),
        dataset or data(),
        person_id=uuid.uuid4(),
        audience=kw.pop("audience", "staff"),
        snapshot=snapshot or (lambda: contextlib.nullcontext(db)),
        **kw,
    )


@pytest.fixture(autouse=True)
def _real_audit(_record, monkeypatch):
    monkeypatch.setattr(road, "record_export", REAL_RECORD)


def lines(db, tenant):
    return db.scalars(select(AuditEvent).where(AuditEvent.tenant_id == tenant.id)).all()


def refused(db, tenant, why, error=road.ExportRefused, match=None, **kw):
    with pytest.raises(error, match=match) as caught:
        take(db, tenant, **kw)
    (event,) = lines(db, tenant)
    assert event.details["refused"] == why
    assert "file_sha256" not in event.details
    return caught.value


def table(body: bytes) -> list[list[str]]:
    return list(csv.reader(io.StringIO(body.decode(), newline="")))


def sheet(body: bytes) -> list[list[str]]:
    main = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    with zipfile.ZipFile(io.BytesIO(body)) as book:
        root = ElementTree.fromstring(book.read("xl/worksheets/sheet1.xml"))  # noqa: S314
    return [
        ["".join(cell.itertext()) for cell in row] for row in root.iter(f"{main}row")
    ]


@pytest.mark.parametrize("file_type", ["csv", "xlsx"])
def test_a_layout_file_and_its_audit_line(db, tenant_row, file_type) -> None:
    result = take(db, tenant_row, layout=layout(file_type), file_type=file_type)
    found = table(result.body) if file_type == "csv" else sheet(result.body)
    assert found[0] == ["account", "amount", "bank", "name"]
    assert found[1][0] == "0001234567" and found[1][2] == "057"
    assert Decimal(found[1][1]) == Decimal("1500.5")
    assert found[1][3] == "'=Ada"  # formula protection, unless the layout says why
    assert result.row_count == 2
    digest = hashlib.sha256(result.body).hexdigest()
    assert (result.layout, result.layout_version, result.file_sha256) == (
        "pay.zenith",
        3,
        digest,
    )
    (event,) = lines(db, tenant_row)
    assert event.entity_id == "pay.payments"
    assert event.details["layout"] == "pay.zenith"
    assert event.details["layout_version"] == 3
    assert event.details["file_sha256"] == digest
    assert event.details["row_count"] == 2
    assert event.details["columns"] == ["account", "amount", "bank", "name"]


def test_as_given_text_needs_a_reason_which_is_audited(db, tenant_row) -> None:
    result = take(db, tenant_row, layout=layout(as_given_reason="bank format"))
    assert table(result.body)[1][3] == "=Ada"
    assert lines(db, tenant_row)[0].details["reason"] == "bank format"


def test_lines_above_no_heading_padding_and_computed_text(db, tenant_row) -> None:
    columns = (
        LayoutColumn("no", (), lambda row, number: number),
        column("account", cell=lambda row, n: row["account"].zfill(12)),
        column("amount", cell=lambda row, n: f"{row['amount']:.2f}"),
        column("bank"),
        LayoutColumn("who", ("name", "due"), lambda r, n: f"{r['name']} {r['due']}"),
    )
    result = take(
        db,
        tenant_row,
        layout=layout(columns=columns, heading=False, above=(("PAY RUN",),)),
    )
    assert table(result.body) == [
        ["PAY RUN", "", "", "", ""],
        ["1", "000001234567", "1500.50", "057", "'=Ada 2026-12-24"],
        ["2", "000007654321", "20.00", "011", "Bode 2026-12-31"],
    ]


def test_without_a_layout_the_viewers_fields_are_written(db, tenant_row) -> None:
    dataset = data()
    result = take(db, tenant_row, dataset, perms=RIGHTS - {"pay.note"})
    assert table(result.body)[0] == [
        "id",
        "Account",
        "Amount",
        "Bank",
        "Name",
        "Due",
    ]
    assert "layout" not in lines(db, tenant_row)[0].details


@pytest.mark.parametrize("missing", ["pay.read", "pay.export", "pay.note"])
def test_each_right_is_needed(db, tenant_row, missing) -> None:
    reader = Reader()
    refused(
        db,
        tenant_row,
        "permission",
        road.ExportForbidden,
        dataset=data(reader),
        layout=layout(columns=(*KEYS, column("note"))),
        perms=RIGHTS - {missing},
    )
    assert reader.queries == []


def test_data_without_an_export_right_cannot_be_exported(db, tenant_row) -> None:
    refused(
        db,
        tenant_row,
        "permission",
        road.ExportForbidden,
        dataset=data(export_permission=None),
    )


def test_a_hidden_field_named_without_a_layout_is_refused(db, tenant_row) -> None:
    refused(
        db,
        tenant_row,
        "permission",
        road.ExportForbidden,
        fields=["note"],
        perms=RIGHTS - {"pay.note"},
    )


@pytest.mark.parametrize(
    "columns",
    [
        (column("amount"), column("bank_code")),  # missing
        (*PAYEE, column("payee_account", "again")),  # doubled
        (*PAYEE, LayoutColumn("ref", ("payee_account", "payee"), lambda r, n: "x")),
        (
            LayoutColumn("A", ("payee_account", "payee"), lambda r, n: r["payee"]),
            column("amount"),
            column("bank_code"),
        ),  # not alone
    ],
)
def test_an_exact_field_stands_once_and_alone(db, tenant_row, columns) -> None:
    refused(
        db, tenant_row, "columns", match="exactly once", layout=bank(columns=columns)
    )


@pytest.mark.parametrize(
    "name, rule",
    [
        ("payee_account", lambda r, n: "9999999999"),  # fixed text instead
        ("payee_account", lambda r, n: r["payee_account"].lstrip("0")),  # left out
        ("payee_account", lambda r, n: ROWS[n % 2]["account"]),  # swapped rows
        ("bank_code", lambda r, n: "NG" + r["bank_code"]),
        ("amount", lambda r, n: f"{r['amount']:.0f}"),  # rounded
    ],
)
@pytest.mark.parametrize("file_type", ["csv", "xlsx"])
def test_an_exact_cell_that_says_otherwise_is_refused_on_read_back(
    db, tenant_row, name, rule, file_type
) -> None:
    columns = tuple(
        column(c.fields[0], cell=rule) if c.fields == (name,) else c for c in PAYEE
    )
    error = refused(
        db,
        tenant_row,
        "content",
        match="not what the data holds",
        layout=bank(file_type, columns),
        file_type=file_type,
    )
    assert "0001234567" not in str(error)


def test_a_file_with_another_number_of_lines_is_refused(
    db, tenant_row, monkeypatch
) -> None:
    write = made._csv
    monkeypatch.setattr(
        made, "_csv", lambda *a, **kw: write(*a, **kw).rsplit(b"\r\n", 2)[0] + b"\r\n"
    )
    refused(db, tenant_row, "content", match="rows of the data", layout=layout())


def test_the_limit_is_counted_and_never_cut(db, tenant_row) -> None:
    set_limit(db, tenant_row, 1)
    reader = Reader()
    refused(db, tenant_row, "limit", road.ExportTooLarge, dataset=data(reader))
    assert reader.queries == []


@pytest.mark.parametrize("counted", [1, 3])
def test_another_number_of_rows_than_counted_is_refused(
    db, tenant_row, counted
) -> None:
    refused(
        db,
        tenant_row,
        "changed",
        road.ExportChanged,
        dataset=data(Reader(counted=counted)),
    )


def test_a_chosen_record_that_is_gone_refuses_the_file(db, tenant_row) -> None:
    reader = Reader(rows=ROWS[:1])
    refused(
        db,
        tenant_row,
        "content",
        match="1 of 2 chosen records",
        dataset=data(reader),
        ids=("1", "2"),
    )


def test_chosen_records_only(db, tenant_row) -> None:
    result = take(db, tenant_row, ids=("2",), dataset=data(Reader(rows=ROWS[1:])))
    assert result.row_count == 1


def test_a_read_outside_a_snapshot_is_refused(db, tenant_row) -> None:
    class Loose:
        def connection(self):
            return self

        def get_isolation_level(self):
            return "READ COMMITTED"

    refused(
        db,
        tenant_row,
        "content",
        match="snapshot",
        snapshot=lambda: contextlib.nullcontext(Loose()),
    )


@pytest.mark.parametrize(
    "why, kw",
    [
        ("format", {"file_type": "xlsx", "layout": layout("csv")}),
        ("format", {"file_type": "txt"}),
        ("format", {"file_type": "pdf"}),
        ("filter", {"filters": {"nobody": "x"}}),
        ("filter", {"period_start": date(2026, 1, 1)}),
        ("columns", {"fields": ["ghost"]}),
        ("columns", {"layout": layout(columns=(*KEYS, column("ghost")))}),
        ("columns", {"layout": bank(columns=(*PAYEE, column("account")))}),
        ("format", {"layout": layout(data="pay.other")}),
        ("format", {"layout": layout(data="payroll_file")}),
    ],
)
def test_what_the_data_does_not_offer_is_refused(db, tenant_row, why, kw) -> None:
    refused(db, tenant_row, why, **kw)


def test_a_pdf_passes_the_same_right_limit_count_and_audit(db, tenant_row) -> None:
    seen = []

    def render(headings, rows):
        seen.append((list(headings), [list(r) for r in rows]))
        return b"%PDF-1.7 x", len(rows)

    result = take(db, tenant_row, file_type="pdf", render=render, max_rows=10)
    assert result.row_count == 2 and seen[0][0][1] == "Account"
    assert seen[0][1][0][4] == "'=Ada"
    (event,) = lines(db, tenant_row)
    assert event.details["format"] == "pdf"
    assert event.details["file_sha256"] == hashlib.sha256(result.body).hexdigest()


@pytest.mark.parametrize(
    "why, error, max_rows, printed",
    [
        ("limit", road.ExportPdfTooLarge, 1, 2),
        ("changed", road.ExportChanged, 10, 1),
    ],
)
def test_a_pdf_is_refused(db, tenant_row, why, error, max_rows, printed) -> None:
    refused(
        db,
        tenant_row,
        why,
        error,
        file_type="pdf",
        render=lambda h, r: (b"%PDF-1", printed),
        max_rows=max_rows,
    )


@pytest.mark.parametrize(
    "kw, match",
    [
        ({"order": ("id", "id")}, "order"),
        ({"order": ("ghost", "id")}, "order"),
        ({"order": ()}, "ends with it"),
        ({"order": ("id", "name")}, "ends with it"),
        ({"key": None}, "ends with it"),
    ],
)
def test_a_bad_declaration_is_refused(kw, match) -> None:
    with pytest.raises(ValueError, match=match):
        data(**kw)


def test_an_example_is_of_the_columns_type() -> None:
    with pytest.raises(ValueError, match="example"):
        SourceColumn("due", ColumnType.DATE, example="2026-01-01")


def _catalogue(**kw) -> dict:
    given = {
        "key": "amount",
        "label": base._t("pay.amount", "Amount"),
        "kind": "money",
    }
    given.update(kw)
    spec = ColumnCatalogueSpec(
        "pay.list", (ColumnSpec(**given),), dataset="pay.payments"
    )
    return {"pay.list": ("pay", spec)}


def _manifests(label_id="pay.amount"):
    dataset = data()
    columns = tuple(
        replace(c, label_id=label_id) if c.name == "amount" else c
        for c in dataset.columns
    )

    class Manifest:
        datasets = (replace(dataset, columns=columns),)

    return (Manifest(),)


def test_a_list_column_agrees_with_its_data_or_the_start_fails() -> None:
    _check_column_sources(_manifests(), _catalogue())
    for wrong in (
        {"label": base._t("pay.amount", "Sum")},
        {"label": base._t("pay.sum", "Amount")},
        {"kind": "text"},
        {"permission": "pay.note"},
    ):
        with pytest.raises(ListSpecError, match="differs"):
            _check_column_sources(_manifests(), _catalogue(**wrong))
    with pytest.raises(ListSpecError, match="unknown data"):
        _check_column_sources((), _catalogue())


def test_a_list_column_and_an_import_field_point_at_the_field() -> None:
    source = SourceColumn(
        "amount",
        ColumnType.MONEY,
        "Amount",
        "pay.note",
        "pay.amount",
        Decimal("1"),
        uses=LOAD,
    )
    shown = ColumnSpec.of(source, sortable=True)
    assert (shown.key, shown.kind, shown.permission) == ("amount", "money", "pay.note")
    assert shown.label == base._t("pay.amount", "Amount")
    read = FieldSpec.of(source, required=True, currency="NGN")
    assert (read.name, read.value_type, read.column_key) == (
        "amount",
        "decimal",
        "amount",
    )
    for wrong in ({"label": shown.label}, {"permission": "x"}):
        with pytest.raises(WordingError, match="owns"):
            ColumnSpec.of(source, **wrong)
    with pytest.raises(FieldDeclarationError, match="owns"):
        FieldSpec.of(source, value_type="text")


def _with_private(name: str) -> Dataset:
    dataset = data()
    return replace(
        dataset,
        columns=tuple(
            replace(c, private=True) if c.name == name else c for c in dataset.columns
        ),
    )


def test_a_private_field_is_never_chosen_by_default(db, tenant_row) -> None:
    result = take(db, tenant_row, _with_private("name"))
    assert "Name" not in table(result.body)[0]
    assert "=Ada" not in result.body.decode()


def test_a_private_field_is_written_when_it_is_picked(db, tenant_row) -> None:
    result = take(db, tenant_row, _with_private("name"), fields=["id", "name"])
    assert table(result.body)[0] == ["id", "Name"]


@pytest.mark.parametrize(
    "name", ["password", "api_token", "portal_pin", "client_secret", "api_key"]
)
def test_a_secret_is_not_a_field(name) -> None:
    with pytest.raises(ValueError, match="secret"):
        data(columns=(*data().columns, SourceColumn(name, private=False)))


# -- yes/no and choices -------------------------------------------------------

STATES = (("paid", LocalizedText("pay.paid", "Paid out")),)


def typed(*more: SourceColumn, rows=None, **values) -> Dataset:
    """``data`` with more fields, whose values every row holds."""
    base_data = data()
    given = [dict(row, **values) for row in ROWS] if rows is None else rows
    return data(
        Reader(rows=given),
        columns=(*base_data.columns, *more),
        filters=tuple(SourceFilter(c.name, reads=()) for c in more),
    )


STATE = SourceColumn("state", ColumnType.CHOICE, "State", choices=STATES)
SENT = SourceColumn("sent", ColumnType.BOOLEAN, "Sent")


def test_a_choice_and_a_yes_no_are_written_as_the_fields_words(db, tenant_row) -> None:
    rows = [
        dict(ROWS[0], state="paid", sent=True),
        dict(ROWS[1], state="old", sent=False),
    ]
    result = take(
        db, tenant_row, typed(STATE, SENT, rows=rows), fields=["state", "sent"]
    )
    assert table(result.body)[1:] == [["Paid out", "Yes"], ["old", "No"]]


@pytest.mark.parametrize("name, value", [("state", "lost"), ("sent", "yes")])
def test_a_filter_refuses_an_unknown_value(db, tenant_row, name, value) -> None:
    dataset = typed(STATE, SENT, state="paid", sent=True)
    refused(db, tenant_row, "filter", dataset=dataset, filters={name: value})


def test_a_filter_takes_its_fields_type() -> None:
    assert typed(STATE).filters[0].type == ColumnType.CHOICE
    with pytest.raises(ValueError, match="another type"):
        data(filters=(SourceFilter("amount", ColumnType.INTEGER, reads=()),))


@pytest.mark.parametrize(
    "kw",
    [
        {"type": ColumnType.CHOICE},
        {"type": ColumnType.CHOICE, "choices": STATES * 2},
        {"type": ColumnType.TEXT, "choices": STATES},
        {"type": ColumnType.BOOLEAN, "choices": STATES},
    ],
)
def test_choices_belong_to_choice_fields(kw) -> None:
    with pytest.raises(ValueError):
        SourceColumn("state", **kw)


def test_an_import_field_takes_label_choices_and_private() -> None:
    source = SourceColumn(
        "state",
        ColumnType.CHOICE,
        "State",
        label_id="pay.state",
        choices=(("open", LocalizedText("pay.open", "Open")),),
        private=True,
        uses=LOAD,
    )
    read = FieldSpec.of(source)
    assert (read.value_type, read.choices) == ("choice", ("open",))
    assert (read.label, read.label_id, read.private) == ("State", "pay.state", True)
    for wrong in ({"private": False}, {"choices": ("x",)}, {"label": "Other"}):
        with pytest.raises(FieldDeclarationError, match="owns"):
            FieldSpec.of(source, **wrong)


# -- types, keys, sensitive names ----------------------------------------------


@pytest.mark.parametrize(
    "kind, value",
    [
        (ColumnType.DATE, "25/12/2026"),
        (ColumnType.DATE, datetime(2026, 1, 1, tzinfo=UTC)),
        (ColumnType.DATETIME, "yesterday"),
        (ColumnType.DATETIME, datetime(2026, 1, 1)),  # no time zone
        (ColumnType.INTEGER, "many"),
        (ColumnType.INTEGER, True),
        (ColumnType.DECIMAL, 1.5),
        (ColumnType.BOOLEAN, 1),
        (ColumnType.TEXT, 7),
    ],
)
def test_a_value_of_another_type_refuses_the_file(db, tenant_row, kind, value) -> None:
    dataset = typed(SourceColumn("odd", kind), odd=value)
    refused(db, tenant_row, "content", match="row 1, field 'odd'", dataset=dataset)


def test_a_record_given_twice_refuses_the_file(db, tenant_row) -> None:
    reader = Reader(rows=[ROWS[0], ROWS[0]])
    refused(
        db,
        tenant_row,
        "content",
        match="given twice",
        dataset=data(reader),
        fields=["name"],
    )


@pytest.mark.parametrize("name", ["bvn", "account_number", "tax_id"])
def test_a_name_that_looks_sensitive_says_private_or_not(name) -> None:
    with pytest.raises(ValueError, match="private or not"):
        SourceColumn(name)
    assert SourceColumn(name, private=False).private is False


@pytest.mark.parametrize("name", ["passcode", "apikey"])
def test_more_names_are_secrets(name) -> None:
    with pytest.raises(ValueError, match="secret"):
        data(columns=(*data().columns, SourceColumn(name, private=True)))


# -- times, currency, audit ----------------------------------------------------


@pytest.mark.parametrize("file_type", ["csv", "xlsx"])
def test_a_time_is_written_in_the_tenants_zone(db, tenant_row, file_type) -> None:
    upsert_by_key(
        db, SettingDomain.display, "timezone", "Africa/Lagos", tenant_id=tenant_row.id
    )
    dataset = typed(
        SourceColumn("at", ColumnType.DATETIME, "At"),
        at=datetime(2026, 1, 1, 12, tzinfo=UTC),
    )
    result = take(db, tenant_row, dataset, fields=["id", "at"], file_type=file_type)
    if file_type == "csv":
        assert table(result.body)[1][1].startswith("01 Jan 2026 13:00")
    else:
        # 2026-01-01 13:00 as Excel counts days.
        assert sheet(result.body)[1][1].startswith("46023.5416")


def money(*currencies) -> Dataset:
    rows = [dict(row, currency=c) for row, c in zip(ROWS, currencies, strict=True)]
    columns = (*data().columns, SourceColumn("currency", label="Currency"))
    return data(Reader(rows=rows), columns=columns, currencies={"amount": "currency"})


def test_two_currencies_need_their_column(db, tenant_row) -> None:
    refused(
        db,
        tenant_row,
        "content",
        match="more than one currency",
        dataset=money("NGN", "USD"),
        fields=["id", "amount"],
    )


@pytest.mark.parametrize(
    "given, fields",
    [
        (("NGN", "USD"), ["amount", "currency"]),
        (("USD", "USD"), ["amount"]),
    ],
)
def test_the_currencies_are_audited(db, tenant_row, given, fields) -> None:
    result = take(db, tenant_row, money(*given), fields=fields)
    assert result.currencies == tuple(sorted(set(given)))
    assert lines(db, tenant_row)[0].details["currencies"] == sorted(set(given))


def test_the_line_has_period_number_chosen_and_no_private_value(db, tenant_row) -> None:
    columns = tuple(
        replace(c, private=True) if c.name == "name" else c for c in data().columns
    )
    dataset = data(
        columns=columns,
        filters=(SourceFilter("name", reads=()), SourceFilter("bank", reads=())),
        dated=True,
    )
    take(
        db,
        tenant_row,
        dataset,
        filters={"name": "Ada Secret", "bank": "057"},
        period_start=date(2026, 1, 1),
        period_end=date(2026, 1, 31),
        ids=("1", "2"),
    )
    details = lines(db, tenant_row)[0].details
    assert details["filters"] == {"name": "", "bank": ""}
    assert (details["period_start"], details["period_end"]) == (
        "2026-01-01",
        "2026-01-31",
    )
    assert details["chosen"] == 2


# -- the smaller ones ----------------------------------------------------------


def test_a_tab_in_a_name_is_cleaned_under_protection(db, tenant_row) -> None:
    rows = [dict(ROWS[0], name="Ada\tB\x07"), ROWS[1]]
    result = take(db, tenant_row, data(Reader(rows=rows)), fields=["name"])
    assert table(result.body)[1] == ["Ada B "]


def test_as_given_text_with_a_tab_names_the_row_and_column(db, tenant_row) -> None:
    rows = [dict(ROWS[0], name="Ada\tB"), ROWS[1]]
    refused(
        db,
        tenant_row,
        "content",
        match="row 1, column 4",
        dataset=data(Reader(rows=rows)),
        layout=layout(as_given_reason="bank format"),
    )


@pytest.mark.parametrize("delimiter", ["0", "'", "="])
def test_a_separator_is_one_of_the_kernels(delimiter) -> None:
    with pytest.raises(ValueError, match="separator"):
        layout(delimiter=delimiter)


def test_a_list_names_its_own_columns(monkeypatch) -> None:
    def catalogue(**kw) -> dict:
        spec = ColumnCatalogueSpec(
            "pay.list",
            (ColumnSpec("actions", base._t("pay.actions", "Actions")),),
            dataset="pay.payments",
            **kw,
        )
        return {"pay.list": ("pay", spec)}

    with pytest.raises(ListSpecError, match="not named as the list's own"):
        _check_column_sources(_manifests(), catalogue())
    _check_column_sources(_manifests(), catalogue(own=("actions",)))
    with pytest.raises(ListSpecError, match="its own"):
        _check_column_sources(_manifests(), catalogue(own=("actions", "amount")))


# -- file kinds ----------------------------------------------------------------

SALARY_ROWS = [
    {"ref": "s1", "staff": "Chi", "acct": "0111", "code": "033", "net": Decimal("9")}
]
SALARY_FEED = FileFeed(
    "bank_payments",
    "salary.payments",
    {"payee_account": "acct", "amount": "net", "bank_code": "code", "payee": "staff"},
)


class SalaryReader(Reader):
    pass


def salary() -> Dataset:
    return Dataset(
        "salary.payments",
        "Salaries",
        (
            SourceColumn("ref"),
            SourceColumn("staff", label="Staff"),
            SourceColumn("acct", label="Account"),
            SourceColumn("code", label="Code"),
            SourceColumn("net", ColumnType.MONEY, "Net"),
        ),
        "pay.read",
        SalaryReader(rows=SALARY_ROWS),
        export_permission="pay.export",
        key="ref",
        order=("ref",),
    )


@pytest.mark.parametrize("make, first", [(data, "0001234567"), (salary, "0111")])
@pytest.mark.parametrize("file_type", ["csv", "xlsx"])
def test_two_objects_share_one_layout_and_keep_their_own_export(
    db, tenant_row, make, first, file_type
) -> None:
    result = take(db, tenant_row, make(), layout=bank(file_type), file_type=file_type)
    read = table if file_type == "csv" else sheet
    assert read(result.body)[0] == ["payee_account", "amount", "bank_code", "payee"]
    assert read(result.body)[1][0] == first
    (event,) = lines(db, tenant_row)
    assert event.details["file_kind"] == "bank_payments"
    assert event.entity_id == make().code
    assert (
        first
        == read(take(db, tenant_row, make(), file_type=file_type).body)[1][
            1 if make is data else 2
        ]
    )


@pytest.mark.parametrize("make", [data, salary])
def test_each_object_has_its_own_pdf_and_the_kinds_layout_none(
    db, tenant_row, make
) -> None:
    def render(headings, rows):
        return b"%PDF-1.7 x", len(rows)

    take(db, tenant_row, make(), file_type="pdf", render=render, max_rows=10)
    with pytest.raises(road.ExportRefused, match="as a PDF"):
        take(
            db,
            tenant_row,
            make(),
            file_type="pdf",
            layout=bank("pdf"),
            render=render,
            max_rows=10,
        )


def test_the_right_to_a_fed_field_is_needed(db, tenant_row) -> None:
    columns = tuple(
        replace(c, permission="pay.note") if c.name == "account" else c
        for c in data().columns
    )
    refused(
        db,
        tenant_row,
        "permission",
        road.ExportForbidden,
        dataset=data(columns=columns),
        layout=bank(),
        perms=RIGHTS - {"pay.note"},
    )


def _modules(kind=BANK, feed=FEED, dataset=None, twice=False):
    feeds = (feed, feed) if twice else (feed,)
    return [
        ModuleManifest(code="pay", version="1.0", datasets=(dataset or data(),)),
        ModuleManifest(
            code="banking", version="1.0", file_kinds=(kind,), file_feeds=feeds
        ),
    ]


def _fed(**changes) -> FileFeed:
    given = dict(FEED.fields)
    given.update(changes)
    return FileFeed(
        "bank_payments", "pay.payments", {k: v for k, v in given.items() if v}
    )


def test_a_good_feed_starts() -> None:
    registry = ContributionRegistry(_modules())
    assert registry.file_feeds() == ((BANK, FEED),)
    assert registry.file_feeds(frozenset({"pay"})) == ()


@pytest.mark.parametrize(
    "kw, match",
    [
        ({"feed": FileFeed("nothing", "pay.payments", FEED.fields)}, "unknown"),
        ({"feed": FileFeed("bank_payments", "pay.none", FEED.fields)}, "unknown"),
        ({"feed": _fed(payee="ghost")}, "not a field of the data"),
        ({"feed": _fed(extra="name")}, "not a field of the kind"),
        ({"feed": _fed(payee="")}, "nothing feeds"),
        ({"feed": _fed(amount="name")}, "another type"),
        ({"feed": _fed(bank_code="account")}, "two exact fields"),
        ({"twice": True}, "declared twice"),
    ],
)
def test_the_start_refuses_a_bad_feed(kw, match) -> None:
    with pytest.raises(ContributionError, match=match):
        ContributionRegistry(_modules(**kw))


def test_the_start_refuses_a_currency_that_is_not_the_amounts_own() -> None:
    kind = replace(
        BANK,
        fields=(*BANK.fields, SourceColumn("currency", example="NGN")),
        currencies={"amount": "currency"},
    )
    with pytest.raises(ContributionError, match="currency of that amount"):
        ContributionRegistry(_modules(kind=kind, feed=_fed(currency="name")))


@pytest.mark.parametrize(
    "kw",
    [
        {"code": "bank.payments"},
        {"exact": ("ghost",)},
        {"fields": (SourceColumn("payee"),), "exact": ()},  # no example
        {"fields": (SourceColumn("payee", permission="x", example="a"),), "exact": ()},
    ],
)
def test_a_bad_file_kind_is_refused(kw) -> None:
    with pytest.raises(ValueError):
        replace(BANK, **kw)


def test_a_reversed_period_is_refused(db, tenant_row) -> None:
    refused(
        db,
        tenant_row,
        "filter",
        match="ends before",
        dataset=data(dated=True),
        period_start=date(2026, 2, 1),
        period_end=date(2026, 1, 1),
    )


def test_the_reader_gets_the_apps_zone(db, tenant_row) -> None:
    upsert_by_key(
        db, SettingDomain.display, "timezone", "Africa/Lagos", tenant_id=tenant_row.id
    )
    reader = Reader()
    take(db, tenant_row, data(reader, dated=True), period_start=date(2026, 1, 1))
    assert str(reader.queries[0].zone) == "Africa/Lagos"


@pytest.mark.parametrize("text", ["line_x000D_", "_x005F_", "a_x000D_x000A_b"])
def test_text_that_looks_like_an_excel_escape_reads_back(db, tenant_row, text) -> None:
    dataset = typed(SourceColumn("ref", label="Ref"), ref=text)
    result = take(db, tenant_row, dataset, fields=["id", "ref"], file_type="xlsx")
    assert result.body


def test_a_preview_writes_the_examples_and_records_nothing(db, tenant_row) -> None:
    chosen = bank(columns=(*PAYEE, column("payee")))
    made_ = made.preview_layout(
        db, tenant_row.id, chosen, BANK.fields, exact=BANK.exact
    )
    assert made_.lines == (
        ("payee_account", "amount", "bank_code", "payee"),
        ("0000000000", "1", "000", "A Person"),
    )
    assert lines(db, tenant_row) == []


@pytest.mark.parametrize(
    ("columns", "why"),
    [
        (PAYEE[1:], "exactly once"),
        ((*PAYEE, column("payee_account")), "exactly once"),
        ((*PAYEE, column("salary")), "does not have"),
    ],
)
def test_a_preview_has_the_field_rules_of_the_file(
    db, tenant_row, columns, why
) -> None:
    with pytest.raises(road.ExportRefused, match=why):
        made.preview_layout(
            db, tenant_row.id, bank(columns=columns), BANK.fields, exact=BANK.exact
        )


@pytest.mark.parametrize("file_type", ["csv", "xlsx"])
def test_a_rule_that_gives_an_amount_writes_a_number(db, tenant_row, file_type) -> None:
    amount = LayoutColumn(
        "Amount",
        ("amount",),
        lambda row, _number: row["amount"].quantize(Decimal("0.01")),
        "0.00",
        type=ColumnType.MONEY,
    )
    result = take(
        db,
        tenant_row,
        layout=layout(file_type, (column("account"), amount, column("bank"))),
        file_type=file_type,
    )
    if file_type == "csv":
        assert table(result.body)[1][1].endswith(".50")
    else:
        main = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
        with zipfile.ZipFile(io.BytesIO(result.body)) as book:
            root = ElementTree.fromstring(book.read("xl/worksheets/sheet1.xml"))  # noqa: S314
        cell = list(root.iter(f"{main}row"))[1][1]
        assert cell.get("t") is None and cell.findtext(f"{main}v").endswith(".50")


def _kept(*cells):
    return (
        column("account"),
        LayoutColumn("Ref", ("name",), lambda row, _n: row["name"], kept_by_excel=True),
        *cells,
    )


def test_only_the_column_kept_by_excel_loses_protection(db, tenant_row) -> None:
    rows = [{**ROWS[0], "name": "0012", "note": "=1+1"}]
    dataset = data(Reader(rows))
    chosen = layout(columns=_kept(column("note"), column("amount"), column("bank")))
    lines_ = table(take(db, tenant_row, dataset, layout=chosen).body)
    assert lines_[1][1] == '="0012"'
    assert lines_[1][2] == "'=1+1"


@pytest.mark.parametrize("value", ["12a", "1-2", '1"&A1&"', "=1", " 12"])
def test_anything_but_digits_is_not_kept_by_excel(db, tenant_row, value) -> None:
    dataset = data(Reader([{**ROWS[0], "name": value}]))
    chosen = layout(columns=_kept(column("amount"), column("bank")))
    refused(
        db, tenant_row, "content", match="only digits", dataset=dataset, layout=chosen
    )


def test_amounts_are_totalled_and_a_changed_total_refuses(db, tenant_row) -> None:
    first = take(db, tenant_row)
    ((name, currency, total),) = first.totals
    assert (name, currency) == ("amount", "")
    assert total == sum((row["amount"] for row in ROWS), Decimal(0))
    again = take(db, tenant_row, expected=(first.row_count, first.totals))
    assert again.row_count == first.row_count
    for expected in (
        (first.row_count, (("amount", "", total + 1),)),
        (first.row_count + 1, first.totals),
    ):
        with pytest.raises(road.ExportRefused, match="changed since"):
            take(db, tenant_row, expected=expected)
    assert lines(db, tenant_row)[-1].details["refused"] == "changed"


# -- Excel's limits are Excel's, formats show the whole value, private filters --

BEYOND = [
    (ColumnType.DECIMAL, Decimal("1234567890.12345678"), "1234567890.12345678"),
    (ColumnType.INTEGER, 12345678901234567, "12345678901234567"),
    (ColumnType.DATE, date(1899, 1, 1), "1899-01-01"),
    (ColumnType.DATETIME, datetime(1899, 1, 1, 12, tzinfo=UTC), None),
]


@pytest.mark.parametrize("kind,value,written", BEYOND)
@pytest.mark.parametrize("file_type", ["csv", "xlsx"])
def test_an_ordinary_list_writes_what_excel_cannot_hold(
    db, tenant_row, kind, value, written, file_type
) -> None:
    dataset = typed(SourceColumn("ref", kind, "Ref"), ref=value)
    result = take(db, tenant_row, dataset, fields=["ref"], file_type=file_type)
    found = (table if file_type == "csv" else sheet)(result.body)[1][0]
    assert found == written if written else found.startswith(("1899", "01", "1 "))


@pytest.mark.parametrize(
    "given,why",
    [
        ("9999", "columns"),
        (";;;", "columns"),
        ('"x"', "columns"),
        ("[Red]0", "columns"),
        ("0,", "columns"),
        ("General", "columns"),
        ("0", "content"),
    ],
)
def test_an_exact_amount_takes_no_format_that_hides_part_of_it(
    db, tenant_row, given, why
) -> None:
    cols = (PAYEE[0], column("amount", number_format=given), PAYEE[2])
    refused(
        db,
        tenant_row,
        why,
        match="format",
        layout=bank("xlsx", cols),
        file_type="xlsx",
    )


@pytest.mark.parametrize("given", [None, "@", "0.00", "#,##0.00"])
def test_an_exact_amount_takes_a_format_that_shows_it(db, tenant_row, given) -> None:
    cols = (PAYEE[0], column("amount", number_format=given), PAYEE[2])
    result = take(db, tenant_row, layout=bank("xlsx", cols), file_type="xlsx")
    assert result.row_count == 2


@pytest.mark.parametrize(
    "text", ["1_500.5", "15005E-1", "\u0661\u0665\u0660\u0660.\u0665", " 1500.5"]
)
@pytest.mark.parametrize("file_type", ["csv", "xlsx"])
def test_an_exact_amount_from_a_rule_is_plain_digits(
    db, tenant_row, text, file_type
) -> None:
    def rule(row, _number):
        return text if row["amount"] > 100 else "20"

    cols = (PAYEE[0], column("amount", cell=rule), PAYEE[2])
    refused(
        db,
        tenant_row,
        "content",
        match="not what the data holds",
        layout=bank(file_type, cols),
        file_type=file_type,
    )


def test_only_a_harmless_filter_value_is_audited(db, tenant_row) -> None:
    rows = [dict(row, bvn="22222222222") for row in ROWS]
    dataset = data(
        Reader(rows),
        columns=(*data().columns, SourceColumn("bvn", private=True)),
        filters=(
            SourceFilter("person_bvn", reads=()),
            SourceFilter("region", recorded=True, reads=()),
            SourceFilter("bvn", recorded=True, reads=()),
        ),
    )
    given = {"person_bvn": "22222222222", "region": "north", "bvn": "22222222222"}
    take(db, tenant_row, dataset, filters=given)
    details = lines(db, tenant_row)[0].details
    assert details["filters"] == {"person_bvn": "", "region": "north", "bvn": ""}


@pytest.mark.parametrize("file_type", ["csv", "xlsx"])
def test_a_wrong_cell_in_the_last_row_alone_is_refused(
    db, tenant_row, file_type
) -> None:
    def last(row, number):
        return "9999999999" if number == len(ROWS) else row["payee_account"]

    columns = (column("payee_account", cell=last), *PAYEE[1:], column("payee"))
    error = refused(
        db,
        tenant_row,
        "content",
        match=f"row {len(ROWS)}, column 1: not what the data holds",
        layout=bank(file_type, columns),
        file_type=file_type,
    )
    assert "9999999999" not in str(error)


@pytest.mark.parametrize("file_type", ["csv", "xlsx"])
def test_a_last_row_that_cannot_be_written_leaves_no_file(
    db, tenant_row, file_type
) -> None:
    def last(row, number):
        return object() if number == len(ROWS) else row["payee_account"]

    columns = (column("payee_account", cell=last), *PAYEE[1:], column("payee"))
    refused(
        db, tenant_row, "content", layout=bank(file_type, columns), file_type=file_type
    )


def _widths(body: bytes) -> list[float]:
    main = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    with zipfile.ZipFile(io.BytesIO(body)) as book:
        root = ElementTree.fromstring(book.read("xl/worksheets/sheet1.xml"))  # noqa: S314
    return [float(col.get("width")) for col in root.iter(f"{main}col")]


def test_a_file_kinds_column_is_as_wide_as_its_longest_value(db, tenant_row) -> None:
    rows = [{**ROWS[0], "amount": Decimal("123456789.5")}, ROWS[1]]
    narrow = tuple(
        column(name, width=3, number_format=code)
        for name, code in (
            ("payee_account", None),
            ("amount", "#,##0.00"),
            ("bank_code", None),
        )
    )
    result = take(
        db,
        tenant_row,
        data(Reader(rows)),
        layout=bank("xlsx", narrow),
        file_type="xlsx",
    )
    account, amount, code = _widths(result.body)
    assert account >= len("0001234567") + 2
    assert amount >= len("123,456,789.50") + 2
    assert code == len("057") + 2  # the values, not the longer heading
    plain = layout("xlsx", tuple(column(n, width=3) for n in ("account", "amount")))
    other = take(db, tenant_row, layout=plain, file_type="xlsx")
    assert _widths(other.body) == [3.0, 3.0]


@pytest.mark.parametrize("file_type", ["xlsx"])
def test_a_made_key_amount_is_never_shown_rounded(db, tenant_row, file_type) -> None:
    amount = LayoutColumn(
        "Amount",
        ("amount",),
        lambda row, _number: row["amount"].quantize(Decimal("0.01")),
        "0",
        type=ColumnType.MONEY,
    )
    chosen = bank(
        file_type,
        (column("payee_account"), replace(amount, fields=("amount",)), PAYEE[2]),
    )
    rows = [{**ROWS[0], "amount": Decimal("1500.55")}]
    refused(
        db,
        tenant_row,
        "content",
        match="hides decimals",
        dataset=data(Reader(rows)),
        layout=chosen,
        file_type=file_type,
    )
    fields = tuple(
        replace(f, example=Decimal("1500.55")) if f.name == "amount" else f
        for f in BANK.fields
    )
    with pytest.raises(road.ExportRefused, match="hides decimals"):
        made.preview_layout(db, tenant_row.id, chosen, fields, exact=BANK.exact)


@pytest.mark.parametrize("file_type", ["csv", "xlsx"])
def test_the_content_shown_is_the_content_made(db, tenant_row, file_type) -> None:
    chosen = layout(file_type)
    first = take(db, tenant_row, layout=chosen, file_type=file_type)
    assert len(first.content_sha256) == 64
    again = take(
        db,
        tenant_row,
        layout=chosen,
        file_type=file_type,
        expected_content_sha256=first.content_sha256,
    )
    assert again.content_sha256 == first.content_sha256
    # Another account, the same count and total.
    rows = [{**ROWS[0], "account": "0009999999"}, ROWS[1]]
    with pytest.raises(road.ExportChanged):
        take(
            db,
            tenant_row,
            data(Reader(rows)),
            layout=chosen,
            file_type=file_type,
            expected=(first.row_count, first.totals),
            expected_content_sha256=first.content_sha256,
        )
    assert lines(db, tenant_row)[-1].details["refused"] == "changed"


def test_a_format_with_a_red_section_shows_the_whole_amount(db, tenant_row) -> None:
    columns = (
        column("payee_account"),
        column("amount", number_format="0.00;[Red]0.00"),
        column("bank_code"),
    )
    chosen = bank("xlsx", columns)
    assert take(db, tenant_row, layout=chosen, file_type="xlsx").row_count == 2
    for amount, why in (("1500.555", "hides decimals"), ("-5.00", "negative amount")):
        rows = [{**ROWS[0], "amount": Decimal(amount)}]
        with pytest.raises(road.ExportRefused, match=why):
            take(db, tenant_row, data(Reader(rows)), layout=chosen, file_type="xlsx")


@pytest.mark.parametrize("made_by_rule", [False, True])
def test_a_red_format_takes_no_negative_amount_in_any_column(
    db, tenant_row, made_by_rule
) -> None:
    extra = (
        {"cell": lambda row, _n: row["amount"], "type": ColumnType.MONEY}
        if made_by_rule
        else {}
    )
    amount = LayoutColumn(
        "Amount", ("amount",), number_format="0.00;[Red]0.00", **extra
    )
    rows = [{**ROWS[0], "amount": Decimal("-5.00")}]
    refused(
        db,
        tenant_row,
        "content",
        match="A negative amount can't stand in this format",
        dataset=data(Reader(rows)),
        layout=layout("xlsx", (column("account"), amount)),
        file_type="xlsx",
    )


@pytest.mark.parametrize("kind", [True, False], ids=["bank file", "list"])
def test_a_heading_never_widens_a_column_it_wraps(db, tenant_row, kind) -> None:
    long = "Account number as the bank asks for it, " * 7
    name = "payee_account" if kind else "account"
    other = "bank_code" if kind else "bank"
    columns = (
        column(name, long, width=20),
        column("amount", long),
        column(other, long, width=4),
    )
    chosen = (bank if kind else layout)("xlsx", columns)
    body = take(db, tenant_row, layout=chosen, file_type="xlsx").body
    stated, unstated, narrow = _widths(body)
    assert stated == 20 and unstated == 30
    # A chosen width gives way to a bank file's own values, not to a heading.
    assert narrow == (5 if kind else 4)
    with zipfile.ZipFile(io.BytesIO(body)) as book:
        assert 'wrapText="1"' in book.read("xl/styles.xml").decode()


# -- lines above the table ----------------------------------------------------

JANUARY = {"period_start": date(2026, 1, 1), "period_end": date(2026, 1, 31)}
ABOVE = (
    ("{organisation}",),
    ("PAY {month}", "{month_short}", "{month_year}", "{period}"),
)


def dated() -> Dataset:
    return data(dated=True)


@pytest.mark.parametrize("file_type", ["csv", "xlsx"])
def test_month_period_and_organisation_stand_above_the_table(
    db, tenant_row, file_type
) -> None:
    result = take(
        db,
        tenant_row,
        dated(),
        file_type=file_type,
        layout=layout(file_type, above=ABOVE),
        **JANUARY,
    )
    found = table(result.body) if file_type == "csv" else sheet(result.body)
    assert found[0][0] == "Acme"
    assert found[1][:3] == ["PAY January 2026", "Jan, 2026", "012026"]
    assert found[1][3].count("2026") == 2 and " - " in found[1][3]


def test_an_organisation_that_reads_as_a_formula_is_written_as_text(
    db, tenant_row
) -> None:
    tenant_row.name = "=1+1"
    db.flush()
    result = take(db, tenant_row, layout=layout(above=(("{organisation}",),)))
    assert table(result.body)[0][0] == "'=1+1"


@pytest.mark.parametrize(
    ("name", "period"),
    [
        ("{month}", {}),
        ("{month}", {"period_start": date(2026, 1, 1)}),
        (
            "{month_year}",
            {"period_start": date(2026, 1, 1), "period_end": date(2026, 2, 1)},
        ),
        ("{period}", {"period_end": date(2026, 1, 31)}),
    ],
)
def test_a_period_the_lines_cannot_name_refuses_the_file(
    db, tenant_row, name, period
) -> None:
    refused(
        db,
        tenant_row,
        "filter",
        dataset=dated(),
        layout=layout(above=((name,),)),
        **period,
    )


@pytest.mark.parametrize("over", [0, 1, 2])
def test_nothing_of_the_period_stands_over_a_key_field(db, tenant_row, over) -> None:
    line = ["", "", ""]
    line[over] = "{month_year}"
    refused(
        db,
        tenant_row,
        "columns",
        match="key field",
        dataset=dated(),
        layout=bank(above=(tuple(line),)),
        **JANUARY,
    )


def test_an_organisation_that_would_split_a_bank_line_refuses(db, tenant_row) -> None:
    tenant_row.name = "Acme, Lagos"
    db.flush()
    above = (("", "", "", "{organisation}"),)
    refused(db, tenant_row, "content", layout=bank(above=above))


# Related fields and further parts.

BANK_ROWS = [{"id": "057", "title": "Zenith"}]


def banks(reader=None, **kw) -> Dataset:
    given = {
        "code": "pay.banks",
        "label": "Banks",
        "columns": (SourceColumn("id"), SourceColumn("title", label="Title")),
        "permission": "bank.read",
        "export_permission": "bank.export",
        "order": ("id",),
        "key": "id",
        "reader": reader or Reader(BANK_ROWS),
    }
    given.update(kw)
    return Dataset(**given)


LINKED = (RelatedColumns("its_bank", "Bank", "pay.banks", "bank", ("title",)),)
BOTH = RIGHTS | {"bank.read", "bank.export"}


@pytest.fixture
def installed(monkeypatch):
    monkeypatch.setattr(made, "installed_datasets", lambda: (banks(),))


def test_a_related_field_needs_read_and_export_of_its_data(
    db, tenant_row, installed
) -> None:
    linked = data(related=LINKED)
    found = table(take(db, tenant_row, linked, BOTH).body)
    assert found[0][-1] == "Bank Title"
    # The second record's bank is not seen: its cell is empty.
    assert [line[-1] for line in found[1:]] == ["Zenith", ""]


@pytest.mark.parametrize("missing", ["bank.read", "bank.export"])
def test_without_both_rights_a_related_field_is_not_in_the_file(
    db, tenant_row, installed, missing
) -> None:
    linked = data(related=LINKED)
    body = take(db, tenant_row, linked, BOTH - {missing}).body
    assert "Zenith" not in body.decode() and "Bank Title" not in body.decode()
    with pytest.raises(road.ExportForbidden):
        take(db, tenant_row, linked, BOTH - {missing}, fields=("its_bank.title",))


class Lines(Reader):
    """Ignores nothing: gives the lines of the owners asked for."""

    def __init__(self, rows, stray=False):
        super().__init__(rows, per_page=50)
        self.stray = stray

    def _theirs(self, query):
        return [r for r in self.rows if self.stray or r["pay"] in query.owners]

    def count(self, db, scope, query):
        return len(self._theirs(query))

    def page(self, db, scope, query):
        self.queries.append(query)
        rows = self._theirs(query)
        return DatasetPage([{k: r[k] for k in query.columns} for r in rows], None)


PAID = [
    {"id": "a", "pay": "1", "what": "rent"},
    {"id": "b", "pay": "2", "what": "fuel"},
    {"id": "c", "pay": "9", "what": "another record's"},
]


def paid(reader=None, **kw) -> Dataset:
    given = {
        "code": "pay.lines",
        "label": "Lines",
        "columns": (SourceColumn("id"), SourceColumn("pay"), SourceColumn("what")),
        "permission": "line.read",
        "export_permission": "line.export",
        "order": ("pay", "id"),
        "key": "id",
        "reader": reader or Lines(PAID),
        "lines_of": LinesOf("pay.payments", "pay"),
    }
    given.update(kw)
    return Dataset(**given)


ALL = RIGHTS | {"line.read", "line.export"}


def with_lines(reader=None, **kw):
    return (ExportPart(paid(reader), fields=("pay", "what"), **kw),)


def test_records_go_with_exactly_their_own_lines(db, tenant_row) -> None:
    reader = Lines(PAID)
    result = take(
        db, tenant_row, perms=ALL, parts=with_lines(reader), fields=("account",)
    )
    assert table(result.body) == [
        ["Account"],
        ["0001234567"],
        ["0007654321"],
        [],
        ["pay", "what"],
        ["1", "rent"],
        ["2", "fuel"],
    ]
    assert reader.queries[0].owners == ("1", "2")
    assert result.row_count == 2
    (event,) = lines(db, tenant_row)
    assert event.details["parts"] == [
        {"data": "pay.lines", "rows": 2, "columns": ["pay", "what"], "filters": []}
    ]


def test_each_part_is_a_sheet_of_the_workbook(db, tenant_row) -> None:
    result = take(
        db,
        tenant_row,
        perms=ALL,
        parts=with_lines(),
        fields=("account",),
        file_type="xlsx",
    )
    with zipfile.ZipFile(io.BytesIO(result.body)) as book:
        assert "rent" in book.read("xl/worksheets/sheet2.xml").decode()
        assert 'name="Lines"' in book.read("xl/workbook.xml").decode()


def test_a_line_of_another_record_refuses_the_file(db, tenant_row) -> None:
    refused(
        db,
        tenant_row,
        "content",
        match="not in the file",
        perms=ALL,
        parts=with_lines(Lines(PAID, stray=True)),
    )


def test_no_record_is_no_line(db, tenant_row) -> None:
    reader = Lines(PAID, stray=True)
    take(
        db,
        tenant_row,
        data(Reader([])),
        ALL,
        parts=with_lines(reader),
        fields=("account",),
    )
    assert reader.queries == []


@pytest.mark.parametrize("missing", ["line.read", "line.export"])
def test_a_part_needs_both_rights_of_its_own(db, tenant_row, missing) -> None:
    refused(
        db,
        tenant_row,
        "permission",
        road.ExportForbidden,
        perms=ALL - {missing},
        parts=with_lines(),
    )


def test_one_row_limit_counts_all_parts(db, tenant_row) -> None:
    set_limit(db, tenant_row, 3)
    refused(db, tenant_row, "limit", road.ExportTooLarge, perms=ALL, parts=with_lines())


def test_lines_go_only_with_their_own_records(db, tenant_row) -> None:
    other = paid(lines_of=LinesOf("pay.other", "pay"))
    refused(
        db,
        tenant_row,
        "columns",
        match="belong",
        perms=ALL,
        parts=(ExportPart(other),),
    )


@pytest.mark.parametrize("order", [("id",), ("what", "id")])
def test_lines_are_ordered_by_owner_then_key(order) -> None:
    with pytest.raises(ValueError, match="owner"):
        paid(order=order)


# The FILE mark, on every road: one field planted without it stays out.

PLANTED = "PLANTED"


class MarkedReader(Reader):
    enforces_uses = True


def marked(reader=None, unmarked="planted", **kw) -> Dataset:
    """The payments with every field marked for files but one."""
    columns = (*data().columns, SourceColumn("planted", example="x"))
    rows = [{**row, "planted": PLANTED} for row in ROWS]
    return data(
        reader or MarkedReader(rows),
        columns=tuple(
            replace(c, uses=Use.LIST if c.name == unmarked else Use.FILE | Use.LIST)
            for c in columns
        ),
        **kw,
    )


def test_an_unmarked_field_is_not_in_the_default_file(db, tenant_row) -> None:
    body = take(db, tenant_row, marked()).body.decode()
    assert "0001234567" in body and PLANTED not in body and "planted" not in body


def test_an_unmarked_field_cannot_be_named(db, tenant_row) -> None:
    refused(
        db,
        tenant_row,
        "columns",
        match="'planted' is not marked for files",
        dataset=marked(),
        fields=("account", "planted"),
    )


@pytest.mark.parametrize("field_name", ["planted", "name"])
def test_a_layout_saved_before_a_field_lost_its_mark_is_refused(
    db, tenant_row, field_name
) -> None:
    saved = layout(columns=(*KEYS, column(field_name)))
    refused(
        db,
        tenant_row,
        "columns",
        match="not marked for files",
        dataset=marked(unmarked=field_name),
        layout=saved,
    )


def test_what_is_read_for_the_file_is_marked_too(db, tenant_row) -> None:
    dataset = marked(unmarked="bank", currencies={"amount": "bank"})
    refused(
        db,
        tenant_row,
        "columns",
        match="'bank' is read for this file",
        dataset=dataset,
        fields=("amount",),
    )


def marked_banks() -> Dataset:
    rows = [{"id": "057", "title": "Zenith", "planted": PLANTED}]
    return banks(
        MarkedReader(rows),
        columns=(
            SourceColumn("id", uses=Use.FILE),
            SourceColumn("title", label="Title", uses=Use.FILE),
            SourceColumn("planted", uses=Use.LIST),
        ),
    )


RELATED = (
    RelatedColumns("its_bank", "Bank", "pay.banks", "bank", ("title", "planted")),
)


def test_an_unmarked_related_field_stays_out(db, tenant_row, monkeypatch) -> None:
    monkeypatch.setattr(made, "installed_datasets", lambda: (marked_banks(),))
    linked = marked(related=RELATED)
    body = take(db, tenant_row, linked, BOTH).body.decode()
    assert "Zenith" in body and PLANTED not in body
    with pytest.raises(road.ExportRefused, match="not marked for files"):
        take(db, tenant_row, linked, BOTH, fields=("its_bank.planted",))


class MarkedLines(Lines):
    enforces_uses = True


def marked_lines() -> Dataset:
    rows = [{**line, "planted": PLANTED} for line in PAID]
    fields = ("id", "pay", "what", "planted")
    return paid(
        MarkedLines(rows),
        columns=tuple(
            SourceColumn(n, uses=Use.LIST if n == "planted" else Use.FILE)
            for n in fields
        ),
    )


def test_an_unmarked_field_of_a_line_stays_out(db, tenant_row) -> None:
    parts = (ExportPart(marked_lines()),)
    result = take(db, tenant_row, marked(), ALL, parts=parts)
    assert "rent" in result.body.decode() and PLANTED not in result.body.decode()
    with pytest.raises(road.ExportRefused, match="not marked for files"):
        take(
            db,
            tenant_row,
            marked(),
            ALL,
            parts=(ExportPart(marked_lines(), fields=("what", "planted")),),
        )


# Only staff get a file, on every road of the kernel.


class CustomerContext:
    """A list's context once it says who asks."""

    def __init__(self, ctx) -> None:
        self.__dict__["_ctx"], self.__dict__["audience"] = ctx, "customer"

    def __getattr__(self, name):
        return getattr(self._ctx, name)


def test_a_customer_gets_no_file(db, tenant_row) -> None:
    refused(db, tenant_row, "permission", road.ExportForbidden, audience="customer")


@pytest.mark.parametrize("asked", ["export", "check", "list road"])
def test_a_customer_context_gets_no_file_on_any_road(db, tenant_row, asked) -> None:
    ctx = CustomerContext(base._ctx(db, tenant_row, perms=RIGHTS))
    given = {"file_type": "csv", "person_id": uuid.uuid4()}
    with pytest.raises(road.ExportForbidden):
        if asked == "export":
            export_dataset(
                ctx,
                data(),
                audience="staff",
                snapshot=lambda: contextlib.nullcontext(db),
                **given,
            )
        elif asked == "check":
            made.check_dataset_export(ctx, data(), audience="staff", **given)
        else:
            made.kernel_export_road(ctx, data(), **given)


def test_the_rights_of_a_file_name_every_right_its_data_can_ask(monkeypatch) -> None:
    from dotmac_kernel import contributions
    from dotmac_kernel.datasets import asked_rights

    others = banks(sees_all="bank.all")
    monkeypatch.setattr(contributions, "installed_datasets", lambda: (others,))
    linked = data(related=LINKED, sees_all="pay.all")
    found = asked_rights(linked)
    assert {linked.permission, linked.export_permission, "pay.all"} <= found
    assert {"bank.read", "bank.export", "bank.all"} <= found
    assert {c.permission for c in linked.columns if c.permission} <= found


def test_the_currency_of_a_related_amount_is_marked_too(
    db, tenant_row, monkeypatch
) -> None:
    rows = [{"id": "057", "title": "Zenith", "fee": "5.00", "cur": "NGN"}]
    others = banks(
        MarkedReader(rows),
        columns=(
            SourceColumn("id", uses=Use.FILE),
            SourceColumn("title", label="Title", uses=Use.FILE),
            SourceColumn("fee", ColumnType.MONEY, "Fee", uses=Use.FILE),
            SourceColumn("cur", uses=Use.LIST),
        ),
        currencies={"fee": "cur"},
    )
    monkeypatch.setattr(made, "installed_datasets", lambda: (others,))
    related = (RelatedColumns("its_bank", "Bank", "pay.banks", "bank", ("fee",)),)
    linked = marked(related=related)
    with pytest.raises(road.ExportRefused, match="not marked for files"):
        take(db, tenant_row, linked, BOTH, fields=("its_bank.fee",))


def test_only_typed_text_loses_its_value_in_the_audit() -> None:
    made = data(
        columns=(*data().columns, SourceColumn("state")),
        filters=(
            SourceFilter("state", values=("open", "paid"), reads=()),
            SourceFilter("lines", ColumnType.INTEGER, reads=()),
            SourceFilter("who", reads=()),
        ),
    )
    assert made.filter_audited("state")
    assert not made.filter_audited("who")


def test_a_file_the_caller_refuses_is_never_read_as_exported(db, tenant_row) -> None:
    with pytest.raises(road.ExportChanged):
        take(db, tenant_row, data(), as_seen=lambda made: False)
    (line,) = lines(db, tenant_row)
    assert line.details["refused"] == "changed"


def test_the_rights_of_data_a_record_field_names_are_asked(monkeypatch) -> None:
    from dotmac_kernel import contributions
    from dotmac_kernel.datasets import asked_rights

    others = banks(sees_all="bank.all")
    monkeypatch.setattr(contributions, "installed_datasets", lambda: (others,))
    named = data(columns=(*data().columns, SourceColumn("bank_id", record=others.code)))
    assert {"bank.read", "bank.export", "bank.all"} <= asked_rights(named)
