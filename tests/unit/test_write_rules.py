"""What may never be changed or deleted is listed, and nothing is refused."""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel import write_rules
from dotmac_kernel.write_rules import Write, never_deleted, refusals
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column


class _Base(DeclarativeBase):
    pass


class _Evidence(_Base):
    __tablename__ = "made_up_evidence"
    id: Mapped[int] = mapped_column(primary_key=True)


class _Parent(_Base):
    __tablename__ = "made_up_parent"
    id: Mapped[int] = mapped_column(primary_key=True)


class _Child(_Base):
    __tablename__ = "made_up_child"
    id: Mapped[int] = mapped_column(primary_key=True)
    parent_id: Mapped[int] = mapped_column(
        sa.ForeignKey("made_up_parent.id", ondelete="CASCADE")
    )


never_deleted("made_up_evidence", "made-up evidence")
never_deleted("made_up_child", "made-up history")


def test_deleting_evidence_is_listed_and_still_done() -> None:
    write_rules.listen()
    engine = sa.create_engine("sqlite://")
    _Base.metadata.create_all(engine)
    with Session(engine) as db:
        row = _Evidence(id=1)
        db.add(row)
        db.commit()
        db.delete(row)
        db.commit()
        assert db.get(_Evidence, 1) is None
    assert any(
        found.table == "made_up_evidence" and "never removed" in found.reason
        for found in write_rules.listed()
    )


def test_a_delete_that_would_take_kept_rows_with_it_says_so() -> None:
    said = refusals(Write(_Parent.__table__, "delete"))  # type: ignore[arg-type]
    assert said == ["the database removes kept rows too: made_up_child"]


def test_the_end_of_a_save_sees_every_row_with_old_and_new_values() -> None:
    write_rules.listen()
    engine = sa.create_engine("sqlite://")
    _Base.metadata.create_all(engine)
    seen: list[tuple[str, object, object]] = []

    def check(db: Session, writes: list[Write]) -> list[tuple[Write, str]]:
        seen.extend((w.operation, w.row, w.new) for w in writes)
        return []

    write_rules.AT_END.append(check)
    try:
        with Session(engine) as db:
            row = _Parent(id=1)
            db.add_all([row, _Parent(id=2)])
            db.commit()
            row.id = 3
            db.commit()
    finally:
        write_rules.AT_END.remove(check)
    assert seen == [
        ("insert", None, {"id": 1}),
        ("insert", None, {"id": 2}),
        ("change", {"id": 1}, {"id": 3}),
    ]


def test_one_save_of_several_flushes_is_judged_once_without_undone_work() -> None:
    write_rules.listen()
    engine = sa.create_engine("sqlite://")
    _Base.metadata.create_all(engine)
    saves: list[list[object]] = []

    def check(db: Session, writes: list[Write]) -> list[tuple[Write, str]]:
        saves.append([w.target.id for w in writes])
        return []

    write_rules.AT_END.append(check)
    try:
        with Session(engine) as db:
            db.add(_Parent(id=1))
            db.flush()
            undone = db.begin_nested()
            db.add(_Parent(id=2))
            db.flush()
            undone.rollback()
            db.add(_Parent(id=3))
            db.commit()
    finally:
        write_rules.AT_END.remove(check)
    assert saves == [[1, 3]]
