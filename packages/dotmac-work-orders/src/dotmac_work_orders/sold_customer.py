"""A visit made by a sale that names no customer: listed, with a button that
takes the customer from the order."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.contributions import partner
from dotmac_kernel.dataset_query import one_of
from dotmac_kernel.lists import ActionRefused, FilterSpec, ListContext, TabSpec
from dotmac_kernel.record_kind import action
from dotmac_kernel.web_surfaces import LocalizedText as T
from sqlalchemy import and_, or_, select

from dotmac_work_orders.booking import customers_choose
from dotmac_work_orders.definitions import VISIT_CHANGE
from dotmac_work_orders.field import fill_place
from dotmac_work_orders.held import order_held
from dotmac_work_orders.lifecycle import Status
from dotmac_work_orders.models import WorkOrder
from dotmac_work_orders.sold import (
    SALE_PERSON_POINT,
    name_service,
    offer_time,
)

_NOBODY: Final = T(
    "work_orders.sale_names_nobody", "The order names nobody, or sales isn't running."
)

SOLD_WITHOUT_CUSTOMER: Final = one_of(
    "sale_customer",
    missing=and_(
        WorkOrder.customer_id.is_(None),
        or_(
            WorkOrder.order_line_id.is_not(None),
            WorkOrder.sold_line_id.is_not(None),
        ),
    ),
)
SALE_CUSTOMER_WORDS: Final = FilterSpec(
    "sale_customer",
    T("work_orders.filter.sale_customer", "Customer of the sale"),
    options=(("missing", T("work_orders.sale_customer.missing", "Not on it")),),
)
TABS: Final = (
    TabSpec("all", T("work_orders.tab.all", "All")),
    TabSpec(
        "sold_no_customer",
        T("work_orders.tab.sold_no_customer", "Sold, no customer"),
        {"sale_customer": "missing"},
        always=False,
    ),
)


def _without(record: Mapping[str, Any]) -> bool:
    sold = record.get("order_line_id") or record.get("sold_line_id")
    return bool(sold) and not record.get("customer_id")


def _ask_time(ctx: ListContext, row: WorkOrder) -> None:
    """As the sale would have, had it named the customer: only the sale's own
    visit (a project step's is planned by staff), and only one nobody has
    planned, held or offered."""
    line = row.order_line_id
    if (
        line is not None
        and row.status == Status.DRAFT.value
        and row.scheduled_start is None
        and customers_choose(ctx.db, ctx.tenant_id)
        and not order_held(ctx.db, ctx.tenant_id, line)
    ):
        offer_time(ctx.db, row)


def _add(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    row = ctx.db.scalar(
        select(WorkOrder)
        .where(WorkOrder.tenant_id == ctx.tenant_id, WorkOrder.id == record_id)
        .with_for_update()
    )
    asked = partner(SALE_PERSON_POINT)
    if row is None or row.customer_id is not None or asked is None:
        raise ActionRefused(_NOBODY)
    found = asked(
        ctx.db, ctx.tenant_id, row.order_id, row.order_line_id or row.sold_line_id
    )
    if found is None:
        raise ActionRefused(_NOBODY)
    row.customer_id = found
    name_service(ctx.db, row)
    fill_place(ctx.db, row)
    ctx.db.flush()
    _ask_time(ctx, row)


ADD_CUSTOMER: Final = action(
    "add_customer",
    T("work_orders.action.add_customer", "Add the customer from the order"),
    VISIT_CHANGE,
    _add,
    confirm=T(
        "work_orders.action.add_customer.confirm",
        "Add the customer from the order? Where customers choose times, they are "
        "asked to choose one.",
    ),
    applies_to=_without,
    unavailable=_NOBODY,
    refusals=(_NOBODY,),
)

__all__ = ["ADD_CUSTOMER", "SALE_CUSTOMER_WORDS", "SOLD_WITHOUT_CUSTOMER", "TABS"]
