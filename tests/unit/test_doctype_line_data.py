"""A document with its lines: the lines' data says whose lines they are."""

from __future__ import annotations

from uuid import UUID

from dotmac_kernel.datasets import LinesOf, Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    THROUGH_PARENT,
    Record,
    forget,
    kind,
    link,
    none,
    text,
    whole,
)
from dotmac_kernel.doctype_resource import module_manifest, resource
from sqlalchemy.orm import Mapped


def _kind(code: str, **more: object):
    more.setdefault("sees", EVERYONE_WITH_THE_RIGHT)
    return kind(
        f"file_{code}",
        code,
        read=f"demo.{code}.read",
        change=f"demo.{code}.change",
        lifecycle=none("made up"),
        **more,  # type: ignore[arg-type]
    )


def test_a_numbered_line_names_its_record() -> None:
    class Bill(Record):
        __tablename__ = "file_bills"
        __kind__ = _kind("bill")
        name: Mapped[str] = text("Name", 100, uses=Use.FORM | Use.LIST)

    class BillLine(Record):
        __tablename__ = "file_bill_lines"
        __kind__ = _kind(
            "billline",
            sees=THROUGH_PARENT,
            parent="bill",
            numbered=True,
            title="what",
        )
        bill: Mapped[UUID] = link("file_bill", "Bill", uses=Use.FORM)
        line: Mapped[int] = whole("Line", minimum=1)
        what: Mapped[str] = text("What", 100, uses=Use.FORM | Use.LIST)

    try:
        data = resource(BillLine).data
        assert data.lines_of == LinesOf("demo.bill", "bill")
        assert data.order == ("bill", "line", "id")
    finally:
        forget(BillLine)
        forget(Bill)


def test_a_kind_gets_its_own_rights_to_take_out_and_load() -> None:
    class Note(Record):
        __tablename__ = "file_notes"
        __kind__ = _kind("note")
        name: Mapped[str] = text("Name", 100, uses=Use.FORM | Use.LIST)

    class Seal(Record):
        __tablename__ = "file_seals"
        __kind__ = _kind("seal", no_export="made up", no_import="made up")
        name: Mapped[str] = text("Name", 100, uses=Use.FORM | Use.LIST)

    try:
        made = module_manifest(resource(Note), resource(Seal), code="demo", version="1")
        rights = {p.code: p for p in made.permissions}
        for code in ("demo.note.export", "demo.note.import"):
            assert rights[code].default_roles == (code,) and rights[code].sensitive
        assert "demo.seal.export" not in rights
        assert "demo.seal.import" not in rights
    finally:
        forget(Seal)
        forget(Note)
