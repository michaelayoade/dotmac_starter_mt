"""New: what only `sees_all` showed is written, once for a whole file."""

from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
from dotmac_kernel import private_reads
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.dataset_query import asc, field, query_dataset
from dotmac_kernel.datasets import STAFF, DatasetQuery, Viewer
from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column


def test_a_file_gives_one_record(monkeypatch: pytest.MonkeyPatch) -> None:
    written: list[Any] = []
    monkeypatch.setattr(private_reads, "_write", lambda k, ids: written.append(ids))
    tenant, person = uuid4(), uuid4()
    with private_reads.gathered():
        private_reads.seen(tenant, person, "a.b", "a.b.read", ["2"])
        private_reads.seen(tenant, person, "a.b", "a.b.read", ["1", "2"])
        assert written == []
    assert written == [["1", "2"]]


def test_a_record_that_cannot_be_written_refuses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(key: Any, ids: Any) -> None:
        raise ConnectionError

    monkeypatch.setattr(private_reads, "_write", broken)
    with pytest.raises(ConnectionError), private_reads.gathered():
        private_reads.seen(uuid4(), uuid4(), "a.b", "a.b.read", ["1"])


ORG, ME, OTHER = UUID(int=1), UUID(int=2), UUID(int=3)


class _Base(DeclarativeBase):
    pass


class Line(_Base):
    __tablename__ = "p_lines"
    id: Mapped[UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[UUID]
    name: Mapped[str]
    owner: Mapped[UUID]


def _lines() -> Any:
    return query_dataset(
        code="p.lines",
        label="Lines",
        permission="p.read",
        model=Line,
        organisation=Line.tenant_id,
        key="id",
        sees_all="p.all",
        own=lambda viewer: Line.owner == viewer.person_id,
        sees_all_recorded="p.lines.private_read",
        order=(asc("name"),),
        fields=tuple(
            field(n, getattr(Line, n), n, label_id=f"p.{n}") for n in ("id", "name")
        ),
    )


def test_the_ordinary_list_records_what_only_sees_all_showed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The list page reads through ``screen``; ``page`` serves API and export."""
    written: list[Any] = []
    monkeypatch.setattr(private_reads, "_write", lambda k, ids: written.append(ids))
    engine = create_engine("sqlite://")
    _Base.metadata.create_all(engine)
    mine, theirs = uuid4(), uuid4()
    with Session(engine) as db:
        db.add(Line(id=mine, tenant_id=ORG, name="a", owner=ME))
        db.add(Line(id=theirs, tenant_id=ORG, name="b", owner=OTHER))
        db.flush()
        data = _lines()
        viewer = Viewer(ME, lambda _: True, STAFF)
        query = DatasetQuery(viewer, ("id", "name"), {}, None, 10)
        scope = TenantScope(ORG)
        shown = data.reader.screen(db, scope, query, order=data.reader.order, offset=0)
        assert len(shown) == 2
        data.reader.page(db, scope, query)
    assert written == [[str(theirs)], [str(theirs)]]


def test_a_total_narrowed_to_one_record_is_written(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    written: list[Any] = []
    monkeypatch.setattr(
        private_reads, "_write", lambda k, ids, by=None: written.append(by)
    )
    engine = create_engine("sqlite://")
    _Base.metadata.create_all(engine)
    with Session(engine) as db:
        data = _lines()
        viewer = Viewer(ME, lambda _: True, STAFF)
        query = DatasetQuery(viewer, ("id",), {}, None, 10)
        data.reader.figure(db, TenantScope(ORG), query, {}, "")
    assert written == [[]]


def test_a_large_file_is_written_in_portions(monkeypatch: pytest.MonkeyPatch) -> None:
    lines: list[int] = []

    @contextmanager
    def session(tenant_id: UUID) -> Any:
        yield None

    monkeypatch.setattr(
        "dotmac_kernel.session_runtime.resolve_database_runtime",
        lambda: SimpleNamespace(recording_session=session),
    )
    monkeypatch.setattr(
        private_reads,
        "write_audit_event",
        lambda db, **said: lines.append(len(said["details"]["ids"])),
    )
    private_reads.seen(ORG, ME, "p.lines", "p.lines.private_read", ["x"] * 2500)
    assert lines == [1000, 1000, 500]


def test_the_applications_own_check_is_not_written(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    written: list[Any] = []
    monkeypatch.setattr(private_reads, "_write", lambda k, ids: written.append(ids))
    engine = create_engine("sqlite://")
    _Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add(Line(id=uuid4(), tenant_id=ORG, name="a", owner=OTHER))
        db.flush()
        viewer = Viewer(ME, lambda _: True, STAFF, system=True)
        query = DatasetQuery(viewer, ("id",), {}, None, 10)
        _lines().reader.page(db, TenantScope(ORG), query)
    assert written == []
