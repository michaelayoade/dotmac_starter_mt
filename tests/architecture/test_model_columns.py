"""A column asked of a model is declared (``scripts/model_columns.py``)."""

from __future__ import annotations

from pathlib import Path

from scripts.model_columns import Repository, findings

_MODELS = """
from sqlalchemy.orm import DeclarativeBase, Mapped, relationship


class Base(DeclarativeBase):
    pass


class Stamped:
    made_at: Mapped[int]


class Holder(Base):
    __tablename__ = "holders"
    name: Mapped[str]


class Thing(Stamped, Base):
    __tablename__ = "things"
    active: Mapped[bool]
    holder: Mapped[Holder] = relationship()

    @property
    def label(self) -> str:
        return ""


Holder.things = relationship(Thing)
"""

_GOOD = """
from sqlalchemy import func, select

from dotmac_made import models
from dotmac_made.models import Holder, Thing


def read(db, thing: Thing, holder: Holder):
    print(thing.active, thing.made_at, thing.label, thing.holder.name)
    print(Thing.__table__.c.active, models.Holder.name, holder.things)
    Thing(active=True)
    query = select(Thing.active, func.count()).group_by(Thing.active)
    for active, count in db.execute(query):
        print(active, count)
    row = db.execute(select(Thing, Holder.name)).one()
    print(row.Thing.active, row.name)


def unknown(anything):
    print(anything.whatever)
"""

_BAD = """
from sqlalchemy import func, select

from dotmac_made import models
from dotmac_made.models import Thing


def one(db, key):
    found = db.get(Thing, key)
    return found.is_active


def two():
    return select(models.Thing.is_on).where(Thing.__table__.c.gone == 1)


def three(db):
    for thing in db.scalars(select(Thing)):
        print(thing.holder.title)
    Thing(colour="red")


def four(db):
    rows = db.execute(select(Thing.active, func.count())).all()
    for a, b, c in rows:
        print(a)
    for thing, total in db.execute(select(Thing, func.count())):
        print(thing.uom, total)
    print(rows[0].size)
"""


def _tree(root: Path, service: str) -> list[str]:
    package = root / "packages" / "dotmac-made" / "src" / "dotmac_made"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("")
    (package / "models.py").write_text(_MODELS)
    (package / "service.py").write_text(service)
    return [line.split(" ", 1)[1] for line in findings(root)]


def test_declared_names_and_what_cannot_be_told_pass(tmp_path: Path) -> None:
    assert _tree(tmp_path, _GOOD) == []


def test_a_name_that_is_not_declared_is_found(tmp_path: Path) -> None:
    assert sorted(_tree(tmp_path, _BAD)) == sorted(
        [
            "Thing has no is_active",
            "Thing has no is_on",
            "Thing has no gone",
            "Holder has no title",
            "Thing has no colour",
            "3 names for a row of 2",
            "Thing has no uom",
            "a row of (active, count) has no size",
        ]
    )


def test_a_model_with_a_base_that_cannot_be_read_is_reported(tmp_path: Path) -> None:
    source = """
from elsewhere import Mixin


class Odd(Mixin):
    __tablename__ = "odd"
"""
    assert _tree(tmp_path, source) == ["Odd can't be judged: base Mixin can't be read"]


def test_what_cannot_be_judged_is_counted_and_fails_nothing(tmp_path: Path) -> None:
    source = """
from typing import Any

from dotmac_made.models import Thing


def loose(anything, other: Any, third: object | None, said: int):
    print(anything.active, anything.holder, other.active, third.whatever)
    print(said.active)


def judged(thing: Thing):
    print(thing.active)
"""
    assert _tree(tmp_path, source) == []
    repository = Repository(tmp_path)
    findings(tmp_path, repository)
    assert (len(repository.loose), repository.loose_reads) == (2, 3)
    assert repository.judged == 2  # thing.active, and Holder.things above


def test_no_column_of_this_repository_is_missing() -> None:
    assert findings() == []
