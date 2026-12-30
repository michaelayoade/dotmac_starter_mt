"""The two tables: what the other application says about one person, and whether
access may be closed on it."""

from __future__ import annotations

from datetime import date, datetime
from typing import Final
from uuid import UUID

from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    Record,
    day,
    flag,
    kept,
    kind,
    none,
    reference,
    text,
)
from dotmac_kernel.modules import module_schema
from dotmac_kernel.party_held import holds, says
from sqlalchemy import DateTime, Integer, String, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column

SCHEMA: Final = module_schema("staffws")
#: Linking is closing: its actions ask the right that manages users.
MANAGE: Final = "access_admin.users.manage"


class StaffOffer(Record):
    __tablename__ = "staff_offers"
    __kind__ = kind(
        "staff_offer",
        "Staff from another system",
        read="staff_workspace.staff_offer.read",
        change="staff_workspace.staff_offer.change",
        lifecycle=none("set by the other application and by its actions"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="name",
        ends=kept("what another application sent is kept"),
        no_import="only the other application adds these",
    )
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "installation_id", "other_id", name="uq_staff_offers_sender"
        ),
        {"schema": SCHEMA},
    )

    installation_id: Mapped[UUID] = mapped_column(Uuid())
    other_id: Mapped[str] = mapped_column(String(80))
    name: Mapped[str] = text("Name", 200, uses=Use.LIST | Use.SEARCH)
    email: Mapped[str | None] = text("E-mail", 320, uses=Use.LIST)
    #: as the other application names it; no right here comes of it
    department: Mapped[str | None] = text(
        "Department there", 100, uses=Use.LIST | Use.FILTER
    )
    #: employed, suspended, left; or gone: no longer on the other list
    standing: Mapped[str] = text("Standing there", 12, uses=Use.LIST | Use.FILTER)
    period: Mapped[date | None] = day("Joined", uses=Use.LIST)
    last_day: Mapped[date | None] = day("Last day", uses=Use.LIST)
    sent_version: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    user_party_id: Mapped[UUID | None] = mapped_column(Uuid())
    linked_by: Mapped[UUID | None] = mapped_column(Uuid())
    #: The leaving already dealt with: it never acts twice.
    acted_for: Mapped[str | None] = mapped_column(String(40))
    acted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: Held by the stop, waiting for a person.
    held_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    hold_id: Mapped[UUID | None] = mapped_column(Uuid())
    #: Held because suspended there.
    pause_id: Mapped[UUID | None] = mapped_column(Uuid())
    #: Role codes the closing took away, offered back to a person.
    ended_roles: Mapped[str | None] = mapped_column(String(2000))


class StaffClosing(Record):
    """One row per company. No row is off."""

    __tablename__ = "staff_closings"
    __kind__ = kind(
        "staff_closing",
        "Automatic closing of access",
        read="staff_workspace.staff_closing.read",
        change="staff_workspace.staff_closing.change",
        lifecycle=none("on or off, by its actions"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="name",
        ends=kept("who switched it is kept"),
        no_import="switched by a person",
    )
    __table_args__ = (
        UniqueConstraint("tenant_id", name="uq_staff_closings_tenant"),
        {"schema": SCHEMA},
    )

    name: Mapped[str] = text("Why", 80, uses=Use.LIST | Use.CREATE)
    automatic: Mapped[bool] = flag("Close access automatically", False, uses=Use.LIST)
    changed_by: Mapped[UUID | None] = mapped_column(Uuid())


TABLES: Final = ("staff_offers", "staff_closings")


# the other application's leaving closes this user
says(StaffOffer.user_party_id, holds("staff record of another system"))


# Ids that are no key in the database, and what each one is.
for _model, _column, _said in (
    (
        StaffClosing,
        "changed_by",
        reference(
            "Changed by",
            why="The staff member who switched it last.",
        ),
    ),
    (
        StaffOffer,
        "installation_id",
        reference(
            "Connection",
            why="The connection the other application's staff record came by.",
        ),
    ),
    (
        StaffOffer,
        "linked_by",
        reference(
            "Matched by",
            why=(
                "Who matched them; empty when unmatched, and passed on when the "
                "record closes their sign-in."
            ),
        ),
    ),
    (
        StaffOffer,
        "hold_id",
        reference(
            "Sign-in hold",
            why="The hold placed on the person's sign-in for this record.",
        ),
    ),
    (
        StaffOffer,
        "pause_id",
        reference(
            "Pause hold",
            why="The hold placed because the person is suspended there.",
        ),
    ),
):
    _model.__table__.c[_column].info.update(_said.column.info)
