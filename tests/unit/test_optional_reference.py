"""``reference(..., of="module.kind")``: an id into a module that may be off.
Written from the meaning of the word; not run."""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from dotmac_kernel import doctype, record_kind
from dotmac_kernel.dataset_query import QueryRefused
from dotmac_kernel.datasets import Use
from dotmac_kernel.exceptions import ConflictError
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column


class _Base(DeclarativeBase):
    pass


class Thing(_Base):
    __tablename__ = "things"
    id: Mapped[UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column()


class Line(_Base):
    __tablename__ = "lines"
    id: Mapped[UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column()
    thing_id: Mapped[UUID | None] = doctype.reference(
        "Thing", why="a test", of="stock.thing", kept="thing_name"
    )
    thing_name: Mapped[str | None] = mapped_column(sa.String(50))


@pytest.mark.parametrize("of", ["thing", "stock.thing.more", "stock."])
def test_of_names_a_module_and_a_kind(of: str) -> None:
    with pytest.raises(doctype.KindError):
        doctype.reference("Thing", why="a test", of=of)


def test_it_is_not_filtered_and_the_kept_name_goes_with_it() -> None:
    with pytest.raises(doctype.KindError):
        doctype.reference("Thing", why="a test", of="stock.thing", uses=Use.FILTER)
    with pytest.raises(doctype.KindError):
        doctype.reference("Thing", why="a test", kept="name")


def _installed(*, works_with: tuple[str, ...], stock: bool) -> list[object]:
    modules = [
        SimpleNamespace(
            code="buying",
            db_schema="mod_buying",
            dependencies=(),
            works_with=works_with,
        )
    ]
    if stock:
        modules.append(SimpleNamespace(code="stock", db_schema="mod_stock"))
    return modules


def _declared(monkeypatch: pytest.MonkeyPatch) -> None:
    tables = {
        "line": sa.Table(
            "lines",
            sa.MetaData(),
            sa.Column(
                "thing_id",
                sa.Uuid(),
                info=Line.__table__.c.thing_id.info,
                nullable=True,
            ),
            sa.Column("thing_name", sa.String(50)),
            schema="mod_buying",
        ),
        "thing": sa.Table("things", sa.MetaData(), schema="mod_stock"),
    }
    monkeypatch.setattr(
        doctype,
        "_KINDS",
        {code: (SimpleNamespace(code=code), code) for code in tables},
    )
    monkeypatch.setattr(doctype, "_table", tables.__getitem__)
    monkeypatch.setattr(doctype, "_USED_BY", {})


def _check(modules: list[object]) -> None:
    doctype._check_optional(
        {m.code: m for m in modules},  # type: ignore[attr-defined]
        {m.db_schema: m for m in modules},  # type: ignore[attr-defined]
    )


def test_a_module_neither_needed_nor_worked_with_is_refused_at_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _declared(monkeypatch)
    with pytest.raises(doctype.KindError, match="works with"):
        _check(_installed(works_with=(), stock=True))


def test_with_its_module_off_nothing_is_asked_of_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _declared(monkeypatch)
    _check(_installed(works_with=("stock",), stock=False))
    assert doctype._USED_BY == {}


def test_a_kind_only_some_compositions_declare_is_said_so(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _declared(monkeypatch)
    del doctype._KINDS["thing"]  # the module is on, without that kind
    modules = _installed(works_with=("stock",), stock=True)
    with pytest.raises(doctype.KindError, match="has no kind"):
        _check(modules)
    column = doctype._table("line").c.thing_id
    said = column.info[doctype._FIELD]
    monkeypatch.setitem(column.info, doctype._FIELD, replace(said, of_variant=True))
    _check(modules)
    assert doctype._USED_BY == {}


def test_a_record_referred_to_is_not_removed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = sa.create_engine("sqlite://")
    _Base.metadata.create_all(engine)
    monkeypatch.setattr(doctype, "_USED_BY", {"things": [(Line.__table__, "thing_id")]})
    tenant = uuid4()
    with Session(engine) as db:
        used = Thing(id=uuid4(), tenant_id=tenant)
        free = Thing(id=uuid4(), tenant_id=tenant)
        db.add_all([used, free, Line(id=uuid4(), tenant_id=tenant, thing_id=used.id)])
        db.commit()
        db.delete(free)
        db.commit()
        db.delete(used)
        with pytest.raises(ConflictError, match="in use"):
            db.commit()
    engine.dispose()


def test_with_its_module_off_the_picker_is_not_offered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def gone(ctx: object, code: str) -> None:
        raise QueryRefused(f"{code}: no installed module declares this data")

    monkeypatch.setattr(record_kind, "dataset_for", gone)
    links = record_kind._Links("stock.thing")
    assert not links.open_to(SimpleNamespace(), "")  # type: ignore[arg-type]
