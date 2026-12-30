"""What every link answers: an ended record is not offered, a binned record
says who still points at it, and a line of a closed record is listed."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from dotmac_kernel import write_rules
from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    BIN,
    Lifecycle,
    not_yet_ended,
    offered_when,
    whole,
)
from dotmac_kernel.recycle_bin import ChildTable, RecordTypeSpec, pointing_at
from dotmac_kernel.write_rules import RecordClosed
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column


class _Base(DeclarativeBase):
    pass


class _Order(_Base):
    __tablename__ = "made_up_order"
    id: Mapped[int] = mapped_column(primary_key=True)
    status: Mapped[str] = mapped_column(sa.String(20), default="draft")
    active: Mapped[bool] = mapped_column(default=True)
    ended_on: Mapped[str | None] = mapped_column(sa.Date(), nullable=True)


class _Line(_Base):
    __tablename__ = "made_up_line"
    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(sa.ForeignKey("made_up_order.id"))
    quantity: Mapped[int] = whole("Quantity", uses=Use.FORM)
    done: Mapped[int] = whole("Done", uses=Use.LIST)


class _Thing(_Base):
    __tablename__ = "made_up_thing"
    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid(), primary_key=True)


class _Part(_Base):
    __tablename__ = "made_up_part"
    id: Mapped[int] = mapped_column(primary_key=True)
    thing_id: Mapped[uuid.UUID] = mapped_column(sa.ForeignKey("made_up_thing.id"))


class _Note(_Base):
    __tablename__ = "made_up_note"
    id: Mapped[int] = mapped_column(primary_key=True)
    thing_id: Mapped[uuid.UUID] = mapped_column(
        sa.ForeignKey("made_up_thing.id", ondelete="CASCADE")
    )


class _Booking(_Base):
    __tablename__ = "made_up_booking"
    id: Mapped[int] = mapped_column(primary_key=True)
    thing_id: Mapped[uuid.UUID] = mapped_column(sa.ForeignKey("made_up_thing.id"))


@pytest.mark.parametrize(
    ("ends", "said"),
    [
        ("active", [str(_Order.active.is_(True))]),
        ("ended_on", [str(not_yet_ended(_Order.ended_on))]),
        (BIN, []),
        ("", []),
    ],
)
def test_an_ended_record_is_not_offered(ends: str, said: list[str]) -> None:
    found = offered_when(_Order, SimpleNamespace(ends=ends))  # type: ignore[arg-type]
    assert [str(item) for item in found] == said


@pytest.fixture
def lines(monkeypatch: pytest.MonkeyPatch) -> Session:
    life = Lifecycle(column="status", start="draft", actions=("close",))  # type: ignore[arg-type]
    kinds = {
        _Order.__table__: SimpleNamespace(lifecycle=life, parent="", numbered=False),
        _Line.__table__: SimpleNamespace(
            code="made_up_line",
            parent="order_id",
            numbered=True,
            lifecycle=Lifecycle("none"),
        ),
    }
    monkeypatch.setattr(write_rules, "_kind", kinds.get)
    write_rules.listen()
    engine = sa.create_engine("sqlite://")
    _Base.metadata.create_all(engine)
    db = Session(engine)
    db.add(_Order(id=1))
    db.add(_Line(id=1, order_id=1, quantity=1, done=0))
    db.commit()
    db.execute(sa.text("UPDATE made_up_order SET status = 'closed'"))
    db.commit()
    return db


def _said() -> set[str]:
    return {
        found.reason
        for found in write_rules.listed()
        if found.table == "made_up_line" and "closed in" in found.reason
    }


@pytest.fixture(autouse=True)
def fresh(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(write_rules, "_listed", {})


def test_a_new_line_on_a_closed_record_is_listed_and_still_written(
    lines: Session,
) -> None:
    lines.add(_Line(id=2, order_id=1, quantity=1, done=0))
    lines.commit()
    assert _said() == {"a line of a record closed in closed"}


def test_a_removed_line_and_a_changed_box_are_listed(lines: Session) -> None:
    lines.get(_Line, 1).quantity = 5  # type: ignore[union-attr]
    lines.commit()
    assert _said()
    write_rules._listed.clear()
    lines.delete(lines.get(_Line, 1))
    lines.commit()
    assert _said()


def test_progress_on_a_line_of_a_closed_record_is_not_listed(lines: Session) -> None:
    lines.get(_Line, 1).done = 1  # type: ignore[union-attr]
    lines.commit()
    assert not _said()


def test_once_moved_to_refused_it_refuses(
    lines: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(write_rules, "REFUSED", [write_rules._closed_lines])
    lines.add(_Line(id=2, order_id=1, quantity=1, done=0))
    with pytest.raises(RecordClosed):
        lines.flush()


def test_a_binned_record_names_who_still_points_at_it() -> None:
    engine = sa.create_engine("sqlite://")
    _Base.metadata.create_all(engine)
    thing = uuid.uuid4()
    spec = RecordTypeSpec(
        "made.up",
        "Thing",
        f"{__name__}:_Thing",
        (f"{__name__}:_Thing",),
        children=(ChildTable(f"{__name__}:_Part", "thing_id"),),
    )
    with Session(engine) as db:
        db.add(_Thing(id=thing))
        db.flush()
        db.add_all([_Part(thing_id=thing), _Note(thing_id=thing)])
        db.flush()
        assert pointing_at(db, uuid.uuid4(), spec, thing) == ()
        db.add(_Booking(thing_id=thing))
        db.flush()
        found = pointing_at(db, uuid.uuid4(), spec, thing)
    assert [(line.label, line.count) for line in found] == [("Made up booking", 1)]
