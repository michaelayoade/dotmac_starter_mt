"""A kind with steps and no money, from its definition alone: its module
declares nothing for the actions."""

from __future__ import annotations

import enum
import uuid

from dotmac_kernel.commands import _place
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    THROUGH_PARENT,
    Record,
    action,
    choice,
    children_of,
    kind,
    link,
    none,
    steps,
)
from dotmac_kernel.modules import ModuleManifest, ModuleRegistry
from dotmac_kernel.record_actions import _found
from sqlalchemy.orm import Mapped


class Stage(enum.StrEnum):
    OPEN = "open"
    CLOSED = "closed"


class Ticket(Record):
    __tablename__ = "kd_tickets"
    __kind__ = kind(
        "kd_ticket",
        "Ticket",
        read="kdesk.read",
        change="kdesk.change",
        lifecycle=steps(
            "stage",
            start="open",
            actions=[
                action(
                    "close",
                    "Close",
                    right="kdesk.close",
                    from_states=["open"],
                    to="closed",
                )
            ],
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
    )
    stage: Mapped[Stage] = choice("Stage", Stage, default=Stage.OPEN)


class TicketLine(Record):
    __tablename__ = "kd_lines"
    __kind__ = kind(
        "kd_line",
        "Line",
        read="kdesk.read",
        change="kdesk.change",
        lifecycle=none("A line moves with its ticket."),
        sees=THROUGH_PARENT,
        parent="ticket_id",
    )
    ticket_id: Mapped[uuid.UUID] = link("kd_ticket", "Ticket")


MODULE = ModuleManifest(
    code="kdesk",
    version="1",
    tables=("kd_tickets", "kd_lines"),
)


def test_the_manifest_gets_what_the_actions_need() -> None:
    name = "kdesk.kd_ticket.close"
    assert name in MODULE.commands
    assert name in MODULE.audit_actions
    assert [p.code for p in MODULE.permissions] == ["kdesk.close"]
    ModuleRegistry([MODULE])  # no lock rank and no money status is asked


def test_the_command_is_there_and_lines_lock_after_their_record() -> None:
    command = _found(Ticket, Ticket.__kind__, "close")
    assert command is not None
    assert command.permission == "kdesk.close"
    assert _place(MODULE, Ticket) < _place(MODULE, TicketLine)
    assert [row[0] for row in children_of("kd_ticket")] == ["kd_line"]
