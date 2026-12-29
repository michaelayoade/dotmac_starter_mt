"""Company, staff, roles and sign-in in the smallest application: app/staff with
People, its link to Party and the link that closes a leaver's access.

Only the set: ``erp_people.ini`` migrates it in the case's own process. The walk
is ``erp_people_road``.
"""

from __future__ import annotations

from dotmac_people.manifest import module as people
from dotmac_people.party_people import module as people_party
from dotmac_people.people_leaver import module as staff_people

from tests.scenarios.small_application import with_modules

ADDED = (people, people_party, staff_people)
assembly = with_modules("erp_people", ADDED)

__all__ = ["ADDED", "assembly", "people", "people_party", "staff_people"]
