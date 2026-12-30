"""Kept within the promised time: the finished clocks that had a target.

One line for each, dated by when it was done. A clock that was only measured, a
cancelled one and one still running are not in it: nothing was promised or
nothing has ended. The team is not in it: the clock keeps it as free text.
"""

from __future__ import annotations

from typing import Final

from dotmac_kernel.dataset_query import equals, field, query_dataset
from dotmac_kernel.datasets import ColumnType, Dataset, Use
from dotmac_kernel.measures import Measure
from dotmac_kernel.web_surfaces import LocalizedText as T

from dotmac_response_obligations.contracts import ClockStatus, ObligationKind
from dotmac_response_obligations.models import ResponseClock

__all__ = ["DATASETS", "MEASURES", "READ"]

READ: Final = "response_obligations.figures.read"
_DATA: Final = "response_obligations.finished_promises"
_LISTED: Final = Use.LIST | Use.FILTER

DATASETS: Final[tuple[Dataset, ...]] = (
    query_dataset(
        code=_DATA,
        label="Finished deadlines",
        permission=READ,
        model=ResponseClock,
        organisation=ResponseClock.tenant_id,
        key="id",
        every_reader_sees_all=True,
        period=ResponseClock.settled_at,
        fields=(
            field("id", ResponseClock.id, "Id"),
            field(
                "at",
                ResponseClock.settled_at,
                "Done",
                ColumnType.DATETIME,
                uses=Use.LIST,
            ),
            field("record_kind", ResponseClock.subject_type, "Kind", uses=Use.LIST),
            field("record", ResponseClock.subject_reference, "Record", uses=Use.LIST),
            field("status", ResponseClock.status, "State", uses=Use.LIST),
            field(
                "met",
                ResponseClock.status == ClockStatus.MET,
                "Within the time",
                ColumnType.BOOLEAN,
                uses=Use.LIST,
            ),
            field(
                "promised",
                ResponseClock.status.in_((ClockStatus.MET, ClockStatus.BREACHED)),
                "Had a deadline",
                ColumnType.BOOLEAN,
                uses=_LISTED,
            ),
            field(
                "kind",
                ResponseClock.kind,
                "Deadline",
                ColumnType.CHOICE,
                choices=tuple(
                    (
                        item.value,
                        T(
                            f"response_obligations.deadline.{item.name.lower()}",
                            item.name.replace("_", " ").capitalize(),
                        ),
                    )
                    for item in ObligationKind
                ),
                uses=_LISTED,
            ),
        ),
        filters=(equals("promised"), equals("kind")),
    ),
)

MEASURES: Final = (
    Measure(
        "response_obligations.within_promised_time",
        "Within the promised time",
        "Deadlines that were met, out of all that ended with a deadline in the "
        "period. Time the clock was paused does not count. Cancelled clocks and "
        "those only measured are left out.",
        _DATA,
        "share",
        "share",
        True,
        value="met",
        person="",
        team="",
        where={"promised": "true"},
        split_by=("kind",),
    ),
)
