"""A computed column answers a page at once and says when it can't be sorted."""

from __future__ import annotations

from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.dataset_query import asc, computed, field, query_dataset
from dotmac_kernel.datasets import ColumnType
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def _none(db, scope, ids):  # noqa: ANN001, ANN202
    return {}


def test_a_computed_column_keeps_its_type_and_right() -> None:
    made = computed(
        "open_amount",
        "Open",
        _none,
        type=ColumnType.DECIMAL,
        permission="money.read",
    )
    assert made.column.type is ColumnType.DECIMAL
    assert made.column.permission == "money.read"
    assert made.order is None


def test_without_an_expression_it_is_shown_and_never_sorted() -> None:
    class Base(DeclarativeBase):
        pass

    class Item(Base):
        __tablename__ = "computed_items"
        id: Mapped[UUID] = mapped_column(primary_key=True)
        tenant_id: Mapped[UUID] = mapped_column()
        name: Mapped[str] = mapped_column(sa.Text)

    data = query_dataset(
        code="test.computed_item",
        label="Items",
        permission="test.read",
        model=Item,
        organisation=Item.tenant_id,
        key="id",
        every_reader_sees_all=True,
        fields=[field("id", Item.id), field("name", Item.name)],
        order=[asc("name")],
        computed=[
            computed("due", "Due", _none, type=ColumnType.DATETIME),
            computed("named", "Named", _none, order=Item.name),
        ],
    )
    assert {c.name for c in data.columns} == {"id", "name", "due", "named"}
    reader = data.reader
    assert "due" not in reader.fields and "due" in reader.related_counts
    assert "named" in reader.fields and "named" not in reader.related_counts
    assert set(reader.answered) == {"due", "named"}
