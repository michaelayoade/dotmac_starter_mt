"""A record served from its definition has an import with the form's fields."""

from __future__ import annotations

from uuid import UUID

from dotmac_banking.manifest import module as banking
from dotmac_imports.definitions import kind_of_resource
from dotmac_imports.kinds import all_kinds
from dotmac_kernel.contributions import ContributionRegistry, install_contributions
from dotmac_kernel.datasets import Use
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
from dotmac_kernel.doctype_resource import resource
from dotmac_kernel.modules import ModuleManifest
from sqlalchemy.orm import Mapped


def _kind(code: str, **more: object):
    more.setdefault("sees", EVERYONE_WITH_THE_RIGHT)
    return kind(
        code,
        code,
        read=f"demo.{code}.read",
        change=f"demo.{code}.change",
        lifecycle=none("made up"),
        **more,  # type: ignore[arg-type]
    )


def test_payees_are_importable_without_saying_more() -> None:
    owner = ModuleManifest(
        code="banking", version="1", datasets=banking.datasets, core=False
    )
    install_contributions(ContributionRegistry([_imports_stub(), owner]))
    found = next(k for k in all_kinds() if k.code == "banking.payee")
    assert found.permission == "banking.payee.import"
    assert found.also == ("banking.payee.change",)
    assert "name" in found.fields.names
    assert "match_count" not in found.fields.names
    assert found.good_rows_permitted and not found.money


def _imports_stub() -> ModuleManifest:
    from dotmac_imports.kinds import KINDS_POINT, ImportKind
    from dotmac_kernel.contributions import ExtensionPoint

    return ModuleManifest(
        code="imports",
        version="1",
        extension_points=(ExtensionPoint(KINDS_POINT, ImportKind),),
    )


def test_a_records_lines_are_loaded_in_the_same_file() -> None:
    class Bill(Record):
        __tablename__ = "load_bills"
        __kind__ = _kind("load_bill")
        number: Mapped[str] = text("Number", 30, uses=Use.FORM | Use.LIST)
        name: Mapped[str] = text("Name", 100, uses=Use.FORM | Use.LIST)

    class BillLine(Record):
        __tablename__ = "load_bill_lines"
        __kind__ = _kind(
            "load_billline",
            sees=THROUGH_PARENT,
            parent="bill",
            numbered=True,
            title="what",
        )
        bill: Mapped[UUID] = link("load_bill", "Bill", uses=Use.FORM)
        line: Mapped[int] = whole("Line", minimum=1)
        what: Mapped[str] = text("What", 100, uses=Use.FORM | Use.LIST)

    try:
        made = resource(Bill, lines=(resource(BillLine),))
        found = kind_of_resource(made, made.data)
        assert found.permission == "demo.load_bill.import"
        assert set(found.also) == {
            "demo.load_bill.change",
            "demo.load_billline.import",
            "demo.load_billline.change",
        }
        assert found.record_key == ("document",)
        assert "load_billline__what" in found.fields.names
        assert "load_billline__bill" not in found.fields.names
    finally:
        forget(BillLine)
        forget(Bill)
