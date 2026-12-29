"""How many staff there were on a day, for a regulator's return. Numbers only.

One line for each return group of the job title, nationality (of the company's
country or not) and gender. What is not recorded is counted as "not recorded",
never guessed. No line names a person or leads to a record. Gender is held by
Party: whoever composes it hands it over (``GENDER_POINT``).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import (
    ContributionError,
    Partner,
    active_contributions,
)
from dotmac_kernel.dataset_query import QueryRefused
from dotmac_kernel.datasets import (
    ColumnType,
    Dataset,
    DatasetPage,
    DatasetQuery,
    SourceColumn,
)
from dotmac_kernel.display import company_country
from dotmac_kernel.exceptions import DomainError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.measures import Measure
from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_resolver import SettingSpec, register_specs, resolve
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from dotmac_people import work
from dotmac_people.models import Designation, Employee
from dotmac_people.records import EmployeePrivate, EmploymentPeriod
from dotmac_people.settings import DOMAIN

CODE: Final = "people.headcount_at_end"
_DATA: Final = "people.headcount"
_RIGHT: Final = "people.private.read"
GENDER_POINT: Final = "people.headcount_gender"
NOT_RECORDED: Final = "not recorded"

GROUPS: Final[SettingSpec[str]] = SettingSpec(
    domain=DOMAIN,
    key="return.groups",
    value_type=SettingValueType("string"),
    default="",
    label="Return groups of job titles",
    description="The groups a regulator's return counts staff by, separated by "
    "commas. A job title is put in one of them.",
)
register_specs([GROUPS])


def groups(db: Session, tenant_id: UUID) -> tuple[str, ...]:
    said = str(resolve(db, GROUPS, tenant_id=tenant_id)).split(",")
    return tuple(dict.fromkeys(one.strip()[:40] for one in said if one.strip()))


class UnknownGroup(DomainError):
    def __init__(self, known: tuple[str, ...]) -> None:
        listed = ", ".join(known) or "none is set yet, in the staff settings"
        super().__init__(
            f"Choose one of the return groups: {listed}.",
            refusal="unknown_return_group",
        )


def check_group(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """A job title's return group is one the settings name, or empty."""
    said = values.get("return_group")
    if said and said not in (known := groups(ctx.db, ctx.tenant_id)):
        raise UnknownGroup(known)


def _genders(
    db: Session, tenant_id: UUID, holds: Any, parties: list[UUID]
) -> Mapping[UUID, str]:
    try:
        added = active_contributions(GENDER_POINT)
    except ContributionError:
        return {}
    found: dict[UUID, str] = {}
    for entry in added:
        if isinstance(entry, Partner):
            source: Any = entry.target
            if not holds(source.right):
                raise QueryRefused("you may not read the identity details it counts")
            found.update(source.genders(db, tenant_id, parties))
    return found


def count(db: Session, tenant_id: UUID, holds: Any, day: Any) -> list[tuple[str, int]]:
    """``(group / nationality / gender, how many)`` employed on ``day``."""
    home = company_country(db, tenant_id)
    if not home:
        raise QueryRefused("the company's country is not set")
    earlier = select(EmploymentPeriod.employee_id).where(
        EmploymentPeriod.tenant_id == tenant_id,
        EmploymentPeriod.taken_back_at.is_(None),
        EmploymentPeriod.started_on <= day,
        EmploymentPeriod.ended_on >= day,
    )
    running = and_(
        Employee.date_of_joining <= day,
        or_(Employee.date_of_leaving.is_(None), Employee.date_of_leaving >= day),
        or_(Employee.status.notin_(work.ENDED), Employee.date_of_leaving.is_not(None)),
    )
    staff = db.execute(
        select(Employee.party_id, Designation.return_group, EmployeePrivate.nationality)
        .outerjoin(
            Designation,
            and_(
                Designation.tenant_id == tenant_id,
                Designation.id == Employee.designation_id,
            ),
        )
        .outerjoin(
            EmployeePrivate,
            and_(
                EmployeePrivate.tenant_id == tenant_id,
                EmployeePrivate.employee_id == Employee.id,
            ),
        )
        .where(
            Employee.tenant_id == tenant_id,
            or_(running, Employee.id.in_(earlier)),
        )
    ).all()
    genders = _genders(db, tenant_id, holds, [party for party, _g, _n in staff])
    known = groups(db, tenant_id)
    found: Counter[str] = Counter()
    for party, group, nationality in staff:
        if not nationality:
            country = NOT_RECORDED
        elif nationality.upper() == home.upper():
            country = "of the company's country"
        else:
            country = "other"
        gender = genders.get(party)
        if not gender or gender == "not_known":
            gender = NOT_RECORDED
        group = group if group in known else NOT_RECORDED
        found[f"{group} / {country} / {gender.replace('_', ' ')}"] += 1
    return sorted(found.items())


class _Reader:
    def _rows(
        self, db: Session, scope: TenantScope, query: DatasetQuery
    ) -> list[dict[str, Any]]:
        day = query.period_end
        if day is None or day >= work.day_of(db, scope.tenant_id):
            raise QueryRefused("choose a period that is over")
        counted = count(db, scope.tenant_id, query.viewer.holds, day)
        return [
            {
                "id": f"{at:05d}",
                "at": day,
                "record_kind": "",
                "record": "",
                "part": part,
                "number": number,
            }
            for at, (part, number) in enumerate(counted)
        ]

    def count(self, db: Session, scope: TenantScope, query: DatasetQuery) -> int:
        return len(self._rows(db, scope, query))

    def page(self, db: Session, scope: TenantScope, query: DatasetQuery) -> DatasetPage:
        found = self._rows(db, scope, query)
        if query.after is not None:
            found = [row for row in found if row["id"] > query.after]
        rows = found[: query.limit]
        more = len(found) > query.limit
        return DatasetPage(rows, rows[-1]["id"] if more else None)


DATA: Final = Dataset(
    code=_DATA,
    label="Staff numbers on a day",
    permission=_RIGHT,
    export_permission=_RIGHT,
    reader=_Reader(),
    key="id",
    order=("id",),
    dated=True,
    columns=(
        SourceColumn("id", label="Id"),
        SourceColumn("at", type=ColumnType.DATE, label="As of"),
        SourceColumn("record_kind", label="Kind"),
        SourceColumn("record", label="Record"),
        SourceColumn("part", label="Group, nationality, gender"),
        SourceColumn("number", type=ColumnType.DECIMAL, label="Staff"),
    ),
    holds_no_money=True,
)

MEASURE: Final = Measure(
    CODE,
    "Staff at the end of the period",
    "Staff employed on the last day, those on leave or suspended among them, "
    "as job title, nationality and gender are recorded when counted. A very "
    "small group can point at one person.",
    _DATA,
    "sum",
    "count",
    None,
    value="number",
    person="",
    team="",
    split_by=("part",),
)

__all__ = [
    "CODE",
    "DATA",
    "GENDER_POINT",
    "GROUPS",
    "MEASURE",
    "NOT_RECORDED",
    "check_group",
    "count",
    "groups",
]
