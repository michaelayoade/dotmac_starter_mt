"""Region: a part of our own working area. Not a Place, which is official.

A module that needs a region on its record links to this one list. A link is a
key with RESTRICT, so a region something uses is never deleted; one no longer
wanted is switched off."""

from __future__ import annotations

from enum import StrEnum
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.orm import Mapped

from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    Record,
    choice,
    flag,
    kind,
    link,
    none,
    text,
)
from dotmac_kernel.doctype import (
    position as position_field,
)

__all__ = ["Colour", "Region"]

_LIST_FORM = Use.LIST | Use.FORM


class Colour(StrEnum):
    GREY = "grey"
    RED = "red"
    ORANGE = "orange"
    YELLOW = "yellow"
    GREEN = "green"
    BLUE = "blue"
    PURPLE = "purple"


class Region(Record):
    __tablename__ = "regions"
    __kind__ = kind(
        "region",
        "Region",
        read="region.read",
        change="region:write",
        lifecycle=none("active or not"),
        sees=EVERYONE_WITH_THE_RIGHT,
        staff_reads=True,
        no_circle=("parent",),
        ends="active",
        same_record=("code",),
    )
    __table_args__ = (
        sa.UniqueConstraint("tenant_id", "code", name="uq_regions_code"),
        # Never two active regions of one name, whatever the letters' case.
        sa.Index(
            "uq_regions_active_name",
            "tenant_id",
            sa.func.lower(sa.column("name")),
            unique=True,
            postgresql_where=sa.text("active"),
            sqlite_where=sa.text("active"),
        ),
        sa.CheckConstraint("parent <> id", name="ck_regions_not_itself"),
    )

    name: Mapped[str] = text("Name", 160, uses=_LIST_FORM | Use.SEARCH)
    code: Mapped[str | None] = text("Code", 40, uses=_LIST_FORM | Use.SEARCH)
    parent: Mapped[UUID | None] = link("region", "Part of", uses=_LIST_FORM)
    colour: Mapped[Colour | None] = choice("Colour", Colour, uses=_LIST_FORM)
    position: Mapped[str | None] = position_field("Map point", uses=_LIST_FORM)
    notes: Mapped[str | None] = text("Notes", uses=Use.FORM)
    active: Mapped[bool] = flag("Active", True, uses=_LIST_FORM | Use.FILTER)
