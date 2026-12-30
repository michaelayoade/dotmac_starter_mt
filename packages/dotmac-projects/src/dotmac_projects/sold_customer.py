"""A project made by a sale that names no customer: listed, with a button that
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
from sqlalchemy import and_, select

from dotmac_projects.definitions import PROJECT_CHANGE
from dotmac_projects.models import Project
from dotmac_projects.sold import SALE_PERSON_POINT

_NOBODY: Final = T(
    "projects.sale_names_nobody", "The order names nobody, or sales isn't running."
)

SOLD_WITHOUT_CUSTOMER: Final = one_of(
    "sale_customer",
    missing=and_(
        Project.customer_id.is_(None),
        Project.order_line_id.is_not(None),
    ),
)
SALE_CUSTOMER_WORDS: Final = FilterSpec(
    "sale_customer",
    T("projects.filter.sale_customer", "Customer of the sale"),
    options=(("missing", T("projects.sale_customer.missing", "Not on it")),),
)
TABS: Final = (
    TabSpec("all", T("projects.tab.all", "All")),
    TabSpec(
        "sold_no_customer",
        T("projects.tab.sold_no_customer", "Sold, no customer"),
        {"sale_customer": "missing"},
        always=False,
    ),
)


def _without(record: Mapping[str, Any]) -> bool:
    return bool(record.get("order_id")) and not record.get("customer_id")


def _add(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    row = ctx.db.scalar(
        select(Project)
        .where(Project.tenant_id == ctx.tenant_id, Project.id == record_id)
        .with_for_update()
    )
    asked = partner(SALE_PERSON_POINT)
    if row is None or row.customer_id is not None or asked is None:
        raise ActionRefused(_NOBODY)
    found = asked(ctx.db, ctx.tenant_id, row.order_id, row.order_line_id)
    if found is None:
        raise ActionRefused(_NOBODY)
    row.customer_id = found
    ctx.db.flush()


ADD_CUSTOMER: Final = action(
    "add_customer",
    T("projects.action.add_customer", "Add the customer from the order"),
    PROJECT_CHANGE,
    _add,
    confirm=T(
        "projects.action.add_customer.confirm", "Add the customer from the order?"
    ),
    applies_to=_without,
    unavailable=_NOBODY,
    refusals=(_NOBODY,),
)

__all__ = ["ADD_CUSTOMER", "SALE_CUSTOMER_WORDS", "SOLD_WITHOUT_CUSTOMER", "TABS"]
