"""Statuses and their actions: declared and checked, not yet carried out."""

from __future__ import annotations

import enum

import pytest
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    KindError,
    Record,
    action,
    choice,
    forget,
    kind,
    reverse,
    steps,
)
from sqlalchemy.orm import Mapped


class State(enum.StrEnum):
    DRAFT = "draft"
    POSTED = "posted"
    REVERSED = "reversed"


POST = action("post", "Post", right="probe.post", from_states=["draft"], to="posted")


def _note(to: str) -> type[Record]:
    back = reverse(right="probe.reverse", from_states=["posted"], to=to)

    class Note(Record):
        __tablename__ = "probe_notes"
        __kind__ = kind(
            "probe_note",
            "Note",
            read="probe.read",
            change="probe.change",
            lifecycle=steps("state", start="draft", actions=[POST, back]),
            sees=EVERYONE_WITH_THE_RIGHT,
        )
        state: Mapped[State] = choice("State", State, default=State.DRAFT)

    return Note


def test_statuses_name_only_values_the_field_has() -> None:
    forget(_note("reversed"))
    with pytest.raises(KindError, match="gone"):
        _note("gone")


def test_a_reversal_asks_a_reason_and_a_name_stands_once() -> None:
    assert reverse(right="r", from_states=["posted"], to="reversed").reason
    with pytest.raises(KindError, match="once"):
        steps("state", start="draft", actions=[POST, POST])
