"""What keeping customers is measured by: customers at risk taken up, contacted,
kept and lost, each with the cases behind it.

How many customers are gained and lost is subscriptions' own figure, counted
there. "Lost" here is a retention case closed as lost and nothing more.
"""

from __future__ import annotations

from typing import Any, Final

from dotmac_kernel.dataset_query import equals, field, query_dataset
from dotmac_kernel.datasets import ColumnType, Dataset, Use
from dotmac_kernel.measures import Measure
from dotmac_kernel.web_surfaces import LocalizedText as T
from sqlalchemy import literal

from dotmac_customers import retention
from dotmac_customers.retention import CaseStatus, RetentionCase, RetentionContact

__all__ = ["DATASETS", "MEASURES"]

_TAKEN: Final = "customers.cases_taken_up"
_CLOSED: Final = "customers.cases_closed"
_CONTACTED: Final = "customers.contacts_made"
_LISTED: Final = Use.LIST | Use.FILTER


def _lines(record: Any, moment: Any, label: str) -> tuple[Any, ...]:
    return (
        field("at", moment, label, ColumnType.DATE, uses=Use.LIST),
        field(
            "record_kind",
            literal("customers.retention_case"),
            "Kind",
            uses=Use.LIST,
        ),
        field("record", record, "Case", uses=Use.LIST),
    )


def _cases(code: str, label: str, moment: Any, said: str, **extra: Any) -> Dataset:
    return query_dataset(
        code=code,
        label=label,
        permission=retention.READ,
        model=RetentionCase,
        organisation=RetentionCase.tenant_id,
        key="id",
        every_reader_sees_all=True,
        period=moment,
        fields=(
            field("id", RetentionCase.id, "Id"),
            *_lines(RetentionCase.id, moment, said),
            *extra.get("fields", ()),
        ),
        filters=extra.get("filters", ()),
    )


DATASETS: Final = (
    _cases(_TAKEN, "Cases taken up", RetentionCase.opened_on, "Opened on"),
    _cases(
        _CLOSED,
        "Cases closed",
        RetentionCase.closed_on,
        "Closed on",
        fields=(
            field(
                "status",
                RetentionCase.status,
                "Result",
                ColumnType.CHOICE,
                choices=tuple(
                    (
                        item.value,
                        T(f"customers.case.{item.value}", item.value.capitalize()),
                    )
                    for item in CaseStatus
                ),
                uses=_LISTED,
            ),
        ),
        filters=(equals("status"),),
    ),
    # who made a contact sees their own; leads see everybody's
    query_dataset(
        code=_CONTACTED,
        label="Contacts made",
        permission=retention.READ,
        model=RetentionContact,
        organisation=RetentionContact.tenant_id,
        key="id",
        sees_all=retention.SETTINGS,
        own=lambda viewer: RetentionContact.by_id == viewer.person_id,
        period=RetentionContact.contacted_on,
        fields=(
            field("id", RetentionContact.id, "Id"),
            *_lines(
                RetentionContact.case_id, RetentionContact.contacted_on, "Contacted on"
            ),
            field("person_id", RetentionContact.by_id, "By", uses=_LISTED),
            field(
                "first_contact",
                RetentionContact.first_contact,
                "First for the case",
                ColumnType.BOOLEAN,
                uses=_LISTED,
            ),
        ),
        filters=(equals("person_id"), equals("first_contact")),
    ),
)


def _count(
    code: str,
    label: str,
    meaning: str,
    data: str,
    higher: bool | None,
    *,
    person: str = "",
    **where: str,
) -> Measure:
    return Measure(
        f"customers.{code}",
        label,
        meaning,
        data,
        "count",
        "count",
        higher,
        person=person,
        team="",
        where=where,
    )


MEASURES: Final = (
    _count(
        "at_risk_taken_up",
        "Customers at risk taken up",
        "Retention cases opened in the period. Customers who only show a fact on "
        "the at-risk list and have no case are not counted.",
        _TAKEN,
        None,
    ),
    _count(
        "at_risk_contacted",
        "Customers at risk contacted",
        "Retention cases whose first noted contact was in the period.",
        _CONTACTED,
        True,
        person="person_id",
        first_contact="true",
    ),
    _count(
        "at_risk_kept",
        "Customers kept",
        "Retention cases closed as kept in the period. A case reopened since is "
        "not counted.",
        _CLOSED,
        True,
        status="kept",
    ),
    _count(
        "at_risk_lost",
        "Cases closed as lost",
        "Retention cases closed as lost in the period. Not the number of "
        "customers lost, which subscriptions counts.",
        _CLOSED,
        False,
        status="lost",
    ),
)
