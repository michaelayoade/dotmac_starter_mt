"""A record is never read past a parent the person may not see: on the list,
the count, search, chosen ids and a file, all from the one query."""

from __future__ import annotations

import os
from collections.abc import Iterator
from uuid import UUID, uuid4

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import ContributionRegistry, install_contributions
from dotmac_kernel.dataset_query import (
    AddedFields,
    asc,
    field,
    query_dataset,
    search,
)
from dotmac_kernel.datasets import STAFF, DatasetQuery, Viewer
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    THROUGH_PARENT,
    Record,
    extends,
    kind,
    link,
    none,
    text,
    whole,
)
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.permissions import PermissionSpec
from sqlalchemy import create_engine
from sqlalchemy.orm import Mapped, Session

from alembic import command
from alembic.config import Config
from tests.owner_scratch import owner_scratch_database


def _kind(code: str, **more: object):
    more.setdefault("sees", EVERYONE_WITH_THE_RIGHT)
    return kind(
        code,
        code,
        read=f"reltest.{code}.read",
        change=f"reltest.{code}.change",
        lifecycle=none("made up"),
        **more,  # type: ignore[arg-type]
    )


class VisOrder(Record):
    __tablename__ = "vis_orders"
    __kind__ = _kind("vis_order")
    name: Mapped[str] = text("Name", 40)
    owner: Mapped[str] = text("Owner", 40)


class VisLine(Record):
    __tablename__ = "vis_lines"
    __kind__ = _kind("vis_line", sees=THROUGH_PARENT, parent="head", numbered=True)
    head: Mapped[UUID] = link("vis_order", "Order")
    line: Mapped[int] = whole("Line", minimum=1)
    words: Mapped[str] = text("Words", 40)


class VisNote(Record):
    __tablename__ = "vis_notes"
    __kind__ = _kind(
        "vis_note",
        extends=extends("kernel", "vis_order", prerequisite="vis.v1"),
    )
    note: Mapped[str] = text("Note", 40)


def _data(code: str, model: type[Record], show: tuple[str, ...], **more: object):
    names = show
    return query_dataset(
        code=code,
        label=code,
        permission=model.__kind__.read,
        model=model,
        organisation=model.tenant_id,
        key="id",
        fields=[field(n, getattr(model, n)) for n in ("id", *names)],
        order=(asc("id"),),
        **more,  # type: ignore[arg-type]
    )


ORDERS = _data(
    "reltest.orders",
    VisOrder,
    show=("name", "owner"),
    sees_all="reltest.all",
    own=lambda viewer: VisOrder.owner == str(viewer.person_id),
)
LINES = _data(
    "reltest.lines",
    VisLine,
    show=("head", "line", "words"),
    filters=(search("words", "words"),),
    every_reader_sees_all=True,
)


def _install(disabled: frozenset[str] = frozenset()) -> None:
    owner = ModuleManifest(
        code="reltest",
        version="1.0.0",
        datasets=(ORDERS, LINES),
        permissions=(PermissionSpec("reltest.all"),),
    )
    other = ModuleManifest(
        code="relnotes",
        version="1.0.0",
        dependencies=("reltest",),
        permissions=(PermissionSpec(VisNote.__kind__.read),),
        added_fields=(
            AddedFields("reltest.orders", VisNote, (field("note", VisNote.note),)),
        ),
    )
    install_contributions(ContributionRegistry([owner, other]), disabled)


@pytest.fixture(scope="module")
def url() -> Iterator[str]:
    with owner_scratch_database("visibility") as scratch:
        old = os.environ.get("MIGRATION_DATABASE_URL")
        os.environ["MIGRATION_DATABASE_URL"] = scratch
        try:
            command.upgrade(Config("alembic.ini"), "heads")
            engine = create_engine(scratch)
            for model in (VisOrder, VisLine, VisNote):
                model.__table__.create(engine)  # type: ignore[attr-defined]
            engine.dispose()
            yield scratch
        finally:
            if old is None:
                del os.environ["MIGRATION_DATABASE_URL"]
            else:
                os.environ["MIGRATION_DATABASE_URL"] = old


def _viewer(person: UUID, *rights: str) -> Viewer:
    return Viewer(person, lambda right: right in rights, STAFF)


def test_a_line_follows_its_orders_visibility(url: str) -> None:
    from dotmac_kernel.models import Tenant

    _install()
    tenant, me, someone = uuid4(), uuid4(), uuid4()
    mine, theirs = uuid4(), uuid4()
    engine = create_engine(url)
    with Session(engine) as db:
        db.add(Tenant(id=tenant, slug=f"v{tenant.hex[:10]}", name="Made up"))
        db.flush()
        db.add_all(
            [
                VisOrder(id=mine, tenant_id=tenant, name="a", owner=str(me)),
                VisOrder(id=theirs, tenant_id=tenant, name="b", owner=str(someone)),
            ]
        )
        db.flush()
        db.add_all(
            [
                VisLine(tenant_id=tenant, head=mine, line=1, words="cable"),
                VisLine(tenant_id=tenant, head=theirs, line=1, words="cable"),
            ]
        )
        db.add(VisNote(id=mine, tenant_id=tenant, note="private"))
        db.flush()
        scope = TenantScope(tenant)
        read = (VisOrder.__kind__.read, VisLine.__kind__.read)

        def ask(viewer: Viewer, **more: object) -> int:
            query = DatasetQuery(viewer, ("head",), {}, None, 10, **more)  # type: ignore[arg-type]
            found = LINES.reader.page(db, scope, query).rows
            assert LINES.reader.count(db, scope, query) == len(found)
            return len(found)

        assert ask(_viewer(me, *read)) == 1
        assert ask(_viewer(me, *read, "reltest.all")) == 2
        assert ask(_viewer(me, VisLine.__kind__.read)) == 0
        searched = DatasetQuery(
            _viewer(me, *read), ("words",), {"words": "cable"}, None, 10
        )
        assert LINES.reader.count(db, scope, searched) == 1

        # The added field is there only with its own right.
        from dotmac_kernel.contributions import installed_datasets

        orders = next(d for d in installed_datasets() if d.code == "reltest.orders")
        assert "note" in {c.name for c in orders.columns}
        with pytest.raises(ValueError, match="permission"):
            orders.reader.page(
                db, scope, DatasetQuery(_viewer(me, *read), ("note",), {}, None, 10)
            )
        noted = _viewer(me, *read, VisNote.__kind__.read)
        rows = orders.reader.page(
            db, scope, DatasetQuery(noted, ("note",), {}, None, 10)
        ).rows
        assert [row["note"] for row in rows] == ["private"]

        _install(frozenset({"relnotes"}))
        orders = next(d for d in installed_datasets() if d.code == "reltest.orders")
        assert "note" not in {c.name for c in orders.columns}
        db.rollback()
    engine.dispose()
