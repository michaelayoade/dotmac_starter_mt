"""What a company says of itself before a journey: who reports to whom,
written by HR in the staff records, and which role approves."""

from __future__ import annotations

from datetime import date
from uuid import UUID

from dotmac_approvals import (
    Definition,
    ProcessDeclaration,
    Step,
    StepKind,
    Who,
    WhoKind,
    processes,
)
from dotmac_approvals.grants import KernelPeople

from tests.scenarios.hired_staff import at_own_address, employed
from tests.scenarios.journey import Held, make
from tests.scenarios.people import Cast


def reporting_line(
    cast: Cast,
    held: Held,
    key: str,
    *people: tuple[str, str],
    joined: date | None = None,
) -> dict[str, UUID]:
    """``people`` from the bottom up, each a name the walk doesn't know yet and a
    role of the pack. HR takes each on by the New page and the administrator
    invites them; the walk signs in as them by that name. Each gets a position
    under the one above and that position from today. Gives their persons."""
    above, persons = "", {}
    said = {} if joined is None else {"joined_on": joined.isoformat()}
    for name, role in reversed(people):
        slot = f"line:{name}"
        with at_own_address():
            persons[name] = employed(
                cast, held, f"{key}:{slot}", f"line {name}", **said
            )
        cast.known(name, persons[name], role)
        held.ids[f"{slot}:employee"] = held.ids[f"line {name}"]
        with cast.acting("hr", "hr_manager") as ctx:
            make(
                ctx,
                held,
                f"{key}:{slot}:position",
                f"{slot}:position",
                "position",
                given={
                    "code": f"{len(held.ids)}-{held.run[:6]}",
                    "name": f"Made-up {name}",
                    **({"parent_id": above} if above else {}),
                },
            )
            make(
                ctx,
                held,
                f"{key}:{slot}:held",
                f"{slot}:held",
                "position_assignment",
                given={
                    "employee_id": held.ids[f"{slot}:employee"],
                    "position_id": held.ids[f"{slot}:position"],
                    "assignment_type": "PRIMARY",
                    "start_date": ctx.now.date().isoformat(),
                },
            )
        above = held.ids[f"{slot}:position"]
    return persons


def approved_by(cast: Cast, declaration: ProcessDeclaration, role: str) -> None:
    """The administrator says which role approves, on the approvals page: a new
    version of the process, saved and published. Hire an approver first."""
    step = Step(StepKind.APPROVAL, "Approver", (Who(WhoKind.ROLE, role),))
    with cast.acting("administrator", "admin") as ctx:
        people = KernelPeople(ctx.db, ctx.tenant_id)
        processes.save_draft(
            ctx.db,
            tenant_id=ctx.tenant_id,
            declaration=declaration,
            definition=Definition(otherwise=(step,)),
            saved_by=UUID(ctx.actor_id),
            people=people,
        )
        processes.publish_definition(
            ctx.db,
            tenant_id=ctx.tenant_id,
            declaration=declaration,
            published_by=UUID(ctx.actor_id),
            people=people,
        )
