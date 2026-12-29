"""People with Party: Party's word on an identity number that waits, the
staff's own dates offered to whatever acts on a date of each person, and the
names of colleagues who work here, to choose one (an installer, a holder).

A link of the two: it is loaded only where both are composed. Without it no
check is said, no date is offered and no colleague is named.
"""

from __future__ import annotations

from dotmac_kernel.contributions import Contribution
from dotmac_kernel.modules import ModuleManifest
from dotmac_party import NAMES_POINT, Named, dates
from dotmac_party.identity import word_for_number

from dotmac_people import number_changes, staff_dates
from dotmac_people.models import SCHEMA, Employee, EmployeeStatus

number_changes.bind_number_word(word_for_number)
staff_dates.offer_dates(dates)

#: Somebody not yet started, or gone, is offered for nothing new.
STAFF_NAMES = Named(
    code="people.staff",
    schema=SCHEMA,
    table=Employee.__tablename__,
    party_column="party_id",
    state_column="status",
    ended=tuple(
        status.value
        for status in (
            EmployeeStatus.DRAFT,
            EmployeeStatus.RESIGNED,
            EmployeeStatus.TERMINATED,
            EmployeeStatus.RETIRED,
        )
    ),
)

module = ModuleManifest(
    code="people_party_link",
    version="0.1.0",
    joins=("people", "party"),
    effects=("none",),
    contributions=(Contribution(NAMES_POINT, STAFF_NAMES),),
)

__all__ = ["module"]
