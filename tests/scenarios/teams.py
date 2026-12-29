"""A visit can be planned only for a technician who is in a work team or holds a
skill: the product's rule. A walk that plans one of ours puts them in a team
first, as the Planner does on the workforce pages. Written new, not run.
"""

from __future__ import annotations

from uuid import UUID

from tests.scenarios.journey import Held, make
from tests.scenarios.people import Cast

PLANNER = ("planner", "planner")


def technician_in_a_team(
    cast: Cast, held: Held, key: str, name: str = "technician"
) -> UUID:
    """The person, hired as Field technician and put in the walk's one team."""
    person = cast.hired(name, "field_technician")
    if "work_team" not in held.ids:
        with cast.acting(*PLANNER) as ctx:
            make(
                ctx,
                held,
                f"{key}:work-team",
                "work_team",
                "workforce_team",
                given={
                    "code": f"T{held.run[:6]}",
                    "name": "Made-up field team",
                    "auto_assign": "true",
                    "active": "true",
                },
            )
    with cast.acting(*PLANNER) as ctx:
        make(
            ctx,
            held,
            f"{key}:member:{name}",
            f"member:{name}",
            "workforce_member",
            given={"team_id": held.ids["work_team"], "person": str(person)},
        )
    return person
