"""A definition on a table that already exists."""

import uuid
from typing import ClassVar

import pytest
import sqlalchemy as sa
from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    KindError,
    existing,
    kind,
    none,
    rules_of,
    text,
)
from dotmac_kernel.doctype_resource import resource
from dotmac_kernel.models import Base
from sqlalchemy.orm import Mapped, mapped_column

_SHOWN = Use.LIST | Use.CREATE | Use.CHANGE


class Old(Base):
    __tablename__ = "zz_old"
    __table_args__: ClassVar = {"schema": "mod_zz"}
    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid(), primary_key=True)
    tenant_id: Mapped[uuid.UUID] = mapped_column(sa.Uuid(), nullable=False)
    name: Mapped[str] = mapped_column(sa.String(40), nullable=False)


def _kind() -> object:
    return kind(
        "zz_old",
        "Old",
        read="zz.zz_old.read",
        change="zz.zz_old.change",
        lifecycle=none("kept"),
        sees=EVERYONE_WITH_THE_RIGHT,
    )


def test_a_different_length_is_refused_and_nothing_is_added() -> None:
    before = len(Old.__table__.constraints)
    with pytest.raises(KindError):
        existing(Old, _kind(), name=text("Name", 80, uses=_SHOWN))
    assert rules_of(Old.__table__) is None
    assert len(Old.__table__.constraints) == before


def test_without_forms_the_records_are_only_read() -> None:
    before = len(Old.__table__.constraints)
    existing(Old, _kind(), name=text("Name", 40, uses=_SHOWN))
    offered = resource(Old).kind.declared.spec.actions
    assert [a.code for a in offered] == []
    assert len(Old.__table__.constraints) == before
    assert rules_of(Old.__table__).drafted is False


class Closed(Base):
    __tablename__ = "zz_closed"
    __table_args__: ClassVar = {"schema": "mod_zz"}
    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid(), primary_key=True)
    tenant_id: Mapped[uuid.UUID] = mapped_column(sa.Uuid(), nullable=False)
    name: Mapped[str] = mapped_column(sa.String(40), nullable=False)
    reopen_token: Mapped[str | None] = mapped_column(sa.String(64))


def test_a_private_column_is_nowhere_in_the_resource() -> None:
    declared = kind(
        "zz_closed",
        "Closed",
        read="zz.zz_closed.read",
        change="zz.zz_closed.change",
        lifecycle=none("kept"),
        sees=EVERYONE_WITH_THE_RIGHT,
    )
    existing(
        Closed, declared, private=("reopen_token",), name=text("Name", 40, uses=_SHOWN)
    )
    made = resource(Closed)
    assert "reopen_token" not in {f.key for f in made.kind.declared.catalogue.columns}
    assert "reopen_token" not in made.headings
