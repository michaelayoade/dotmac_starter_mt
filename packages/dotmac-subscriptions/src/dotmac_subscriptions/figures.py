"""What the count of customers is measured by: gained, lost and returned, from
the same lines the list shows. A month's figure is the month each was counted
in, so it stays what it was."""

from __future__ import annotations

from typing import Final

from dotmac_kernel.dataset_query import equals, field, query_dataset
from dotmac_kernel.datasets import ColumnType, Use
from dotmac_kernel.measures import Measure
from dotmac_kernel.web_surfaces import LocalizedText as T
from sqlalchemy import literal

from dotmac_subscriptions import movements
from dotmac_subscriptions.movements import Happened, SubscriptionMovement

__all__ = ["DATASETS", "MEASURES"]

_LINES: Final = "subscriptions.movements_counted"
_LISTED: Final = Use.LIST | Use.FILTER

DATASETS: Final = (
    query_dataset(
        code=_LINES,
        label="Customers gained, lost and returned",
        permission=movements.SEE,
        model=SubscriptionMovement,
        organisation=SubscriptionMovement.tenant_id,
        key="id",
        every_reader_sees_all=True,
        period=SubscriptionMovement.counted_on,
        fields=(
            field("id", SubscriptionMovement.id, "Id"),
            field(
                "at",
                SubscriptionMovement.counted_on,
                "Counted on",
                ColumnType.DATE,
                uses=Use.LIST,
            ),
            field(
                "record_kind",
                literal("subscriptions.movement"),
                "Kind",
                uses=Use.LIST,
            ),
            field("record", SubscriptionMovement.id, "Line", uses=Use.LIST),
            field(
                "happened",
                SubscriptionMovement.happened,
                "What happened",
                ColumnType.CHOICE,
                choices=tuple(
                    (
                        item.value,
                        T(
                            f"subscriptions.movement.{item.value}",
                            item.value.capitalize(),
                        ),
                    )
                    for item in Happened
                ),
                uses=_LISTED,
            ),
            field(
                "handed_over",
                SubscriptionMovement.handed_over,
                "Handed over",
                ColumnType.BOOLEAN,
                uses=_LISTED,
            ),
        ),
        filters=(equals("happened"), equals("handed_over")),
    ),
)


def _count(code: str, label: str, meaning: str, happened: str, higher: bool) -> Measure:
    return Measure(
        f"subscriptions.{code}",
        label,
        meaning,
        _LINES,
        "count",
        "count",
        higher,
        person="",
        team="",
        where={"happened": happened, "handed_over": "false"},
    )


MEASURES: Final = (
    _count(
        "customers_gained",
        "Customers gained",
        "Customers whose first service started. One who came by taking over "
        "another customer's service is left out.",
        "gained",
        True,
    ),
    _count(
        "customers_lost",
        "Customers lost",
        "Customers with nothing running for the days the setting says, and no "
        "sold service still waited for. Not renewing counts; owing does not. A "
        "service handed to another customer is left out. A prepaid service not "
        "paid for the setting's days counts, dated the last paid day.",
        "lost",
        False,
    ),
    _count(
        "customers_returned",
        "Customers returned",
        "Customers counted as lost who started a service again, or paid again. "
        "A service taken over from another customer is left out.",
        "returned",
        True,
    ),
)
