"""Protections of the review of 26 December 2026 that nothing else held."""

from __future__ import annotations

import io
import uuid
import warnings
import zipfile
from types import SimpleNamespace

import pytest
import xlwt
from dotmac_imports import pages, workbook
from dotmac_imports.contracts import (
    FieldDeclarationError,
    FieldSet,
    FieldSpec,
    ImportRefused,
    MalformedSource,
)
from dotmac_imports.kinds import FileChoice
from dotmac_imports.old_workbook import OldWorkbook

from tests.imports_kit import make_kind
from tests.unit.test_import_workbook import book, number, rows, sheet, text


def test_rejected_rows_go_to_the_sender_or_one_who_sees_all(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    held: set[str] = set()
    monkeypatch.setattr(pages, "held_rights", lambda db, caller, codes: held)
    at = SimpleNamespace(db=None, caller=SimpleNamespace(person_id="me"))
    run = SimpleNamespace(files_released_at=None, failed_rows=1, created_by="other")
    assert not pages.may_take_rejected(at, run)  # type: ignore[arg-type]
    held.add(pages.SEE_ALL_PERMISSION)
    assert pages.may_take_rejected(at, run)  # type: ignore[arg-type]


def test_starting_again_asks_the_right_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse(*_: object) -> None:
        raise ImportRefused("right_missing", "gone")

    queued: list[object] = []
    run = SimpleNamespace(status="pending", kind="widgets.receipts")
    monkeypatch.setattr(pages, "get_run", lambda db, caller, run_id: run)
    monkeypatch.setattr(pages, "get_kind", lambda code: make_kind())
    monkeypatch.setattr(pages, "require_rights", refuse)
    monkeypatch.setattr(pages, "_start", lambda at, run_id: queued.append(run_id))
    at = SimpleNamespace(db=None, caller=None)
    with pytest.raises(ImportRefused):
        pages.start_again(at, uuid.uuid4())  # type: ignore[arg-type]
    assert queued == []


def test_money_may_not_leave_rows_out() -> None:
    with pytest.raises(FieldDeclarationError, match="all or nothing"):
        make_kind(money=True, good_rows_permitted=True)


def test_a_total_needs_a_required_number() -> None:
    fields = FieldSet((FieldSpec("amount", value_type="decimal", label="Amount"),))
    total = FileChoice("total", "Total", value_type="decimal", total_of="amount")
    with pytest.raises(FieldDeclarationError, match="required number"):
        make_kind(
            fields=fields, choices=(total,), money=True, good_rows_permitted=False
        )


def test_columns_of_references_and_kept_text_stay_text() -> None:
    fields = FieldSet(
        (
            FieldSpec("code", label="Code", keeps_text=True),
            FieldSpec(
                "account", label="Account", value_type="reference", reference_key="id"
            ),
            FieldSpec("amount", label="Amount", value_type="decimal"),
        )
    )
    mapping = SimpleNamespace(pairs=(("code", "C"), ("account", "A"), ("amount", "M")))
    kind = SimpleNamespace(fields=fields)
    assert pages._text_headings(kind, mapping) == {"C", "A"}  # type: ignore[arg-type]


def test_what_is_really_unpacked_is_counted(monkeypatch: pytest.MonkeyPatch) -> None:
    opened = workbook.Workbook(book(sheet(text("a"), text("1"))))
    monkeypatch.setattr(workbook, "MAX_UNPACKED_BYTES", 10)
    with pytest.raises(MalformedSource, match="unpacks to too much"):
        opened.to_csv(opened.sheet())


def test_a_part_named_twice_is_refused() -> None:
    out = io.BytesIO(book(sheet(text("a"))))
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # zipfile warns about the second name
        with zipfile.ZipFile(out, "a") as archive:
            archive.writestr("xl/workbook.xml", "<workbook/>")
    with pytest.raises(MalformedSource, match="twice"):
        workbook.Workbook(out.getvalue())


def test_a_hidden_sheet_of_a_new_workbook_is_not_read() -> None:
    data = book(sheet(text("hush")), sheet(text("shown")))
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as old, zipfile.ZipFile(out, "w") as new:
        for name in old.namelist():
            body = old.read(name).decode()
            body = body.replace('<sheet name="S1"', '<sheet state="hidden" name="S1"')
            new.writestr(name, body)
    opened = workbook.Workbook(out.getvalue())
    assert [s.name for s in opened.sheets] == ["S2"]


def test_a_hidden_sheet_of_an_old_workbook_is_not_read() -> None:
    made = xlwt.Workbook()
    hidden = made.add_sheet("S1")
    hidden.write(0, 0, "hush")
    hidden.visibility = 1
    made.add_sheet("S2").write(0, 0, "shown")
    made.set_active_sheet(1)
    out = io.BytesIO()
    made.save(out)
    assert [s.name for s in OldWorkbook(out.getvalue()).sheets] == ["S2"]


def test_dates_of_a_1904_workbook() -> None:
    data = book(sheet(text("Date"), number("44620", 1)))
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as old, zipfile.ZipFile(out, "w") as new:
        for name in old.namelist():
            body = old.read(name).decode()
            if name == "xl/workbook.xml":
                body = body.replace("<sheets>", '<workbookPr date1904="1"/><sheets>')
            new.writestr(name, body)
    assert rows(out.getvalue())[1] == ["2026-03-01"]
    assert rows(data)[1] == ["2022-02-28"]
