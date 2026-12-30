"""Lines, a parent and steps: what resource() declares for them."""

import uuid
from enum import StrEnum
from typing import ClassVar

from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    THROUGH_PARENT,
    Record,
    action,
    choice,
    kind,
    link,
    none,
    reverse,
    steps,
    text,
    whole,
)
from dotmac_kernel.doctype_resource import (
    module_manifest,
    resource,
    with_resources,
)
from sqlalchemy.orm import Mapped


class State(StrEnum):
    DRAFT = "draft"
    SENT = "sent"


class Head(Record):
    __tablename__ = "zz_heads"
    __table_args__: ClassVar = {"schema": "mod_zz"}
    __kind__ = kind(
        "zz_head",
        "Head",
        read="zz.zz_head.read",
        change="zz.zz_head.change",
        lifecycle=steps(
            "status",
            start="draft",
            actions=(
                action(
                    "send",
                    "Send",
                    right="zz.zz_head.send",
                    from_states=("draft",),
                    to="sent",
                    reason=True,
                    sets=("note",),
                ),
                reverse(right="zz.zz_head.reverse", from_states=("sent",), to="draft"),
            ),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
    )
    name: Mapped[str] = text(
        "Name", 50, uses=Use.LIST | Use.PICK | Use.CREATE | Use.CHANGE
    )
    note: Mapped[str] = text("Note", 50, uses=Use.LIST | Use.CHANGE | Use.CREATE)
    status: Mapped[State] = choice("Status", State, default=State.DRAFT, uses=Use.LIST)


class Row(Record):
    __tablename__ = "zz_rows"
    __table_args__: ClassVar = {"schema": "mod_zz"}
    __kind__ = kind(
        "zz_row",
        "Row",
        read="zz.zz_row.read",
        change="zz.zz_row.change",
        lifecycle=none("a line"),
        sees=THROUGH_PARENT,
        parent="head",
        numbered=True,
        title="name",
    )
    head: Mapped[uuid.UUID] = link(
        "zz_head", "Head", uses=Use.LIST | Use.PICK | Use.CREATE | Use.CHANGE
    )
    line: Mapped[int] = whole("Line", uses=Use.LIST)
    name: Mapped[str] = text(
        "Name", 50, uses=Use.LIST | Use.PICK | Use.CREATE | Use.CHANGE
    )
    note: Mapped[str] = text("Note", 50, uses=Use.LIST | Use.CHANGE | Use.CREATE)


class Second(Record):
    __tablename__ = "zz_seconds"
    __table_args__: ClassVar = {"schema": "mod_zz"}
    __kind__ = kind(
        "zz_second",
        "Second",
        read="zz.zz_second.read",
        change="zz.zz_second.change",
        lifecycle=none("added where composed"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="name",
    )
    name: Mapped[str] = text(
        "Name", 50, uses=Use.LIST | Use.PICK | Use.CREATE | Use.CHANGE
    )


def test_a_further_record_joins_the_module_staff_pages() -> None:
    module = module_manifest(
        resource(Head, lines=(resource(Row),)),
        code="zz",
        version="0.1.0",
        core=False,
        short_code="zz",
        migration_prefix="zz",
        migration_branch="zz",
    )
    (before,) = module.web_surfaces

    composed = with_resources(module, resource(Second))

    (staff,) = composed.web_surfaces
    assert staff.code == "staff"
    assert staff.routers[: len(before.routers)] == before.routers
    assert len(staff.routers) == len(before.routers) + 1
    assert [item.code for item in staff.navigation] == [
        *(item.code for item in before.navigation),
        "zz.zz_second",
    ]
    assert staff.navigation[-1].order > max(item.order for item in before.navigation)
    assert len(staff.pages) == len(before.pages) + 2
    rights = {p.code for p in composed.permissions}
    assert {"zz.zz_head.read", "zz.zz_second.read", "zz.zz_second.change"} <= rights
    assert module.web_surfaces == (before,)
    assert "zz.zz_second.read" not in {p.code for p in module.permissions}


def test_one_declaration_brings_lines_steps_and_rights() -> None:
    head = resource(Head, lines=(resource(Row),))
    module = module_manifest(
        head,
        code="zz",
        version="0.1.0",
        core=False,
        short_code="zz",
        migration_prefix="zz",
        migration_branch="zz",
    )

    offered = [a.code for a in head.kind.declared.spec.actions]
    assert offered == ["create", "change", "send", "reverse"]
    assert {p.code for p in module.permissions} == {
        "zz.zz_head.read",
        "zz.zz_head.change",
        "zz.zz_head.send",
        "zz.zz_head.reverse",
        "zz.zz_row.read",
        "zz.zz_row.change",
    }
    assert {"zz_heads", "zz_rows"} <= set(module.tables)
