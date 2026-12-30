"""Place: the list an area is picked from (country, state, local government,
area). Always one level higher, so ``parent`` can't form a circle; ``replaced_by``
stays on the same level, and neither together may close one."""

from __future__ import annotations

from enum import StrEnum
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from dotmac_kernel import regions as _regions  # noqa: F401 (the kind)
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

__all__ = ["Level", "Place"]

_LIST_FORM = Use.LIST | Use.FORM


class Level(StrEnum):
    COUNTRY = "country"
    STATE = "state"
    LOCAL_GOVERNMENT = "local_government"
    AREA = "area"


class Place(Record):
    __tablename__ = "places"
    __kind__ = kind(
        "place",
        "Place",
        read="place.read",
        change="place.change",
        lifecycle=none("active or not"),
        sees=EVERYONE_WITH_THE_RIGHT,
        staff_reads=True,
        no_circle=("parent", "replaced_by"),
        ends="active",
    )
    __table_args__ = (
        sa.UniqueConstraint("tenant_id", "id", "level", name="uq_places_level"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "parent", "parent_level"],
            ["places.tenant_id", "places.id", "places.level"],
            name="fk_places_one_level_higher",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "replaced_by", "level"],
            ["places.tenant_id", "places.id", "places.level"],
            name="fk_places_replaced_same_level",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "(level = 'country') = (parent IS NULL)", name="ck_places_parent"
        ),
        sa.CheckConstraint("city IS NULL OR level = 'area'", name="ck_places_city"),
        sa.CheckConstraint("replaced_by <> id", name="ck_places_not_itself"),
    )

    name: Mapped[str] = text("Name", 160, uses=_LIST_FORM | Use.SEARCH)
    position: Mapped[str | None] = position_field("Map point", uses=_LIST_FORM)
    level: Mapped[Level] = choice("Level", Level, uses=_LIST_FORM | Use.FILTER)
    #: Worked out by the database, so a parent is always the next level up.
    parent_level: Mapped[str | None] = mapped_column(
        sa.String(16),
        sa.Computed(
            "CASE level WHEN 'state' THEN 'country' "
            "WHEN 'local_government' THEN 'state' "
            "WHEN 'area' THEN 'local_government' END"
        ),
    )
    parent: Mapped[UUID | None] = link("place", "Belongs to", uses=_LIST_FORM)
    city: Mapped[str | None] = text("City", 120, uses=_LIST_FORM)
    other_names: Mapped[str | None] = text("Other names", uses=Use.FORM | Use.SEARCH)
    official_code: Mapped[str | None] = text("Official code", 40, uses=_LIST_FORM)
    active: Mapped[bool] = flag("Active", True, uses=_LIST_FORM | Use.FILTER)
    replaced_by: Mapped[UUID | None] = link("place", "Replaced by", uses=Use.FORM)
    #: The company's own part of its working area that this place is in.
    region_id: Mapped[UUID | None] = link(
        "region", "Region", uses=_LIST_FORM | Use.FILTER
    )
