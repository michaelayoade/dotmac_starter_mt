"""A definition says who besides staff sees a kind; nothing else is given."""

from __future__ import annotations

from uuid import UUID

import pytest
from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    KindError,
    Record,
    forget,
    kind,
    none,
    shown_to,
    text,
)
from dotmac_kernel.doctype_resource import module_manifest, resource
from dotmac_kernel.web_surfaces import CUSTOMER
from sqlalchemy import Uuid
from sqlalchemy.orm import Mapped, mapped_column


def _kind(code: str, **more: object):
    return kind(
        code,
        code,
        read=f"demo.{code}.read",
        change=f"demo.{code}.change",
        lifecycle=none("made up"),
        sees=EVERYONE_WITH_THE_RIGHT,
        **more,  # type: ignore[arg-type]
    )


def test_only_the_named_fields_are_given_under_the_audiences_own_right() -> None:
    class Ticket(Record):
        __tablename__ = "seen_tickets"
        __kind__ = _kind(
            "seen_ticket",
            shown=(shown_to(CUSTOMER, account="holder", fields=("name",)),),
        )
        name: Mapped[str] = text("Name", 100, uses=Use.FORM | Use.LIST)
        note: Mapped[str] = text("Note", 100, uses=Use.FORM | Use.LIST)
        holder: Mapped[UUID] = mapped_column(Uuid())

    try:
        made = resource(Ticket)
        given = {c.name for c in made.data.columns if CUSTOMER in c.to}
        assert given == {"name"}
        (shown,) = made.data.shown_to
        assert shown.read == "demo.seen_ticket.customer" and not shown.files
        rights = {
            p.code: p
            for p in module_manifest(made, code="demo", version="1").permissions
        }
        assert rights[shown.read].sensitive
    finally:
        forget(Ticket)


def test_an_audience_is_told_whose_records_it_sees() -> None:
    with pytest.raises(KindError, match="whose records"):
        _kind("seen_nothing", shown=(shown_to(CUSTOMER, fields=("name",)),))


def test_what_they_may_change_is_named_and_is_what_they_see() -> None:
    with pytest.raises(KindError, match="only what they see"):
        shown_to(CUSTOMER, account="holder", fields=("name",), changes=("note",))
    with pytest.raises(KindError, match="never changes"):
        _kind(
            "seen_owner",
            shown=(
                shown_to(
                    CUSTOMER,
                    account="holder",
                    fields=("name", "holder"),
                    changes=("holder",),
                ),
            ),
        )
