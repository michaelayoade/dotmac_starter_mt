"""Parents, lines, links with details and keys into other modules."""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID

import pytest
from dotmac_kernel.doctype import (
    BIN,
    EVERYONE_WITH_THE_RIGHT,
    THROUGH_PARENT,
    KindError,
    Record,
    action,
    extends,
    forget,
    kept,
    kind,
    link,
    none,
    seen_through,
    steps,
    whole,
)
from dotmac_kernel.relationships import relationships
from sqlalchemy.orm import Mapped


def _kind(code: str, **more: object):
    more.setdefault("sees", EVERYONE_WITH_THE_RIGHT)
    return kind(
        code,
        code,
        read=f"{code}.read",
        change=f"{code}.change",
        lifecycle=none("made up"),
        **more,  # type: ignore[arg-type]
    )


@pytest.fixture
def made() -> Iterator[list[type[Record]]]:
    classes: list[type[Record]] = []
    yield classes
    for cls in reversed(classes):
        forget(cls)


def test_a_line_is_seen_through_its_record_and_numbered(made: list) -> None:
    class Order(Record):
        __tablename__ = "rel_orders"
        __kind__ = _kind("rel_order")

    class OrderLine(Record):
        __tablename__ = "rel_order_lines"
        __kind__ = _kind(
            "rel_order_line", sees=THROUGH_PARENT, parent="order", numbered=True
        )
        order: Mapped[UUID] = link("rel_order", "Order")
        line: Mapped[int] = whole("Line", minimum=1)

    made += [Order, OrderLine]
    table = OrderLine.__table__
    assert seen_through(table) == (("order", "rel_order"),)  # type: ignore[arg-type]
    assert "uq_rel_order_lines_line" in {c.name for c in table.constraints}


def test_a_link_with_details_has_two_parents(made: list) -> None:
    class Person(Record):
        __tablename__ = "rel_people"
        __kind__ = _kind("rel_person")

    class Firm(Record):
        __tablename__ = "rel_firms"
        __kind__ = _kind("rel_firm")

    class Contact(Record):
        __tablename__ = "rel_contacts"
        __kind__ = _kind(
            "rel_contact", sees=THROUGH_PARENT, parent="person", also=("firm",)
        )
        person: Mapped[UUID] = link("rel_person", "Person")
        firm: Mapped[UUID] = link("rel_firm", "Firm")

    made += [Person, Firm, Contact]
    assert seen_through(Contact.__table__) == (  # type: ignore[arg-type]
        ("person", "rel_person"),
        ("firm", "rel_firm"),
    )


def test_the_other_end_of_a_link_with_facts_decides_no_visibility(
    made: list,
) -> None:
    class Person(Record):
        __tablename__ = "rel_end_people"
        __kind__ = _kind("rel_end_person")

    class Firm(Record):
        __tablename__ = "rel_end_firms"
        __kind__ = _kind("rel_end_firm")

    class Contact(Record):
        __tablename__ = "rel_end_contacts"
        __kind__ = _kind(
            "rel_end_contact",
            sees=THROUGH_PARENT,
            parent="firm",
            other_end="person",
        )
        firm: Mapped[UUID] = link("rel_end_firm", "Firm")
        person: Mapped[UUID] = link("rel_end_person", "Person")

    made += [Person, Firm, Contact]
    assert seen_through(Contact.__table__) == (  # type: ignore[arg-type]
        ("firm", "rel_end_firm"),
    )
    found = sorted(
        item.id.split(":")[0]
        for item in relationships()
        if ".rel_end_contact." in item.id
    )
    assert found == ["details", "details"]


def test_the_other_end_needs_a_parent() -> None:
    with pytest.raises(KindError, match="second link"):
        _kind("rel_end_none", other_end="person")


def test_how_a_record_ends_is_one_of_three(made: list) -> None:
    for given in (BIN, kept("it is evidence")):
        assert _kind("rel_ends", ends=given).ends == given
    assert _kind("rel_fixed", fixed="history").fixed == "history"
    with pytest.raises(KindError, match="never removed"):
        _kind("rel_both", ends=BIN, fixed="history")
    with pytest.raises(KindError, match="why"):
        kept("  ")

    class Named(Record):
        __tablename__ = "rel_named"
        __kind__ = _kind("rel_named")

    made.append(Named)
    with pytest.raises(KindError, match="ends="):

        class Wrong(Record):
            __tablename__ = "rel_wrong_end"
            __kind__ = _kind("rel_wrong_end", ends="no_such_field")


def test_undone_by_names_another_action_or_says_why() -> None:
    def one(code: str, undone_by: str):
        return action(
            code,
            code,
            right="rel.x",
            from_states=("draft",),
            to="done",
            undone_by=undone_by,
        )

    held = steps(
        "status", start="draft", actions=(one("send", "A sent message stays sent."),)
    )
    assert held.actions[0].undone_by
    with pytest.raises(KindError, match="another action"):
        steps("status", start="draft", actions=(one("send", "unsend"),))


def test_a_parent_that_is_no_link_is_refused() -> None:
    with pytest.raises(KindError, match="no link"):

        class Lost(Record):
            __tablename__ = "rel_lost"
            __kind__ = _kind("rel_lost", sees=THROUGH_PARENT, parent="nothing")


def test_a_block_uses_the_records_id(made: list) -> None:
    class Customer(Record):
        __tablename__ = "rel_customers"
        __kind__ = _kind("rel_customer")

    class Terms(Record):
        __tablename__ = "rel_terms"
        __kind__ = _kind(
            "rel_terms",
            extends=extends("kernel", "rel_customer", prerequisite="rel.v1"),
        )

    made += [Customer, Terms]
    table = Terms.__table__
    assert seen_through(table) == (("id", "rel_customer"),)  # type: ignore[arg-type]
    assert "fk_rel_terms_id" in {c.name for c in table.constraints}
