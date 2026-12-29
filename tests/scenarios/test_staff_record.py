"""The employee record is kept: department, grade, position, competencies with
their proof, qualifications, dependants, the job description the person says
they have read, the place they work, who reports to whom, and the papers on a
qualification, on the person's own page and on the staff record itself.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID

import pytest
from dotmac_kernel.datasets import OWN
from dotmac_kernel.doctype_resource import (
    add_staff_file,
    do_own,
    own_files_open,
    resource_of,
    tell_own_file,
)
from dotmac_kernel.record_files import record_files_road
from dotmac_kernel.testing.kind_conformance import World
from dotmac_people.records import JobDescriptionRead
from dotmac_people.reporting_line import SECTION
from sqlalchemy import select

from tests.scenarios.journey import Held, act, asked_in_new, kind, make
from tests.scenarios.people import Cast, reached_at

#: The roles of the pack that keep the record: the officer writes what a person
#: can do and reads about their job, the manager the rest.
OFFICER = ("officer", "hr_officer")
HR = ("hr", "hr_manager")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E47")
def test_the_employee_record_is_kept(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    run = held.run[:8]
    person = cast.person("recorded worker")

    def new(
        name: str, code: str, given: dict[str, str], by: tuple[str, str] = HR
    ) -> None:
        with cast.acting(*by) as ctx:
            make(ctx, held, f"{key}:{name}", name, code, given=given)

    with cast.acting(*HR) as ctx:
        day = ctx.now.date().isoformat()
        address = reached_at(ctx, person)
    new(
        "employee",
        "employee",
        {"contact": address, "use_them": "on", "joined_on": day},
    )
    new("department", "staff_department", {"code": f"D{run}", "name": f"Field {run}"})
    new("title", "job_title", {"code": f"T{run}", "name": f"Fitter {run}"})
    new("grade", "grade", {"code": f"G{run}", "name": f"Grade {run}"})

    # the positions, one under the other
    new("above", "position", {"code": f"A{run}", "name": f"Lead {run}"})
    new(
        "position",
        "position",
        {"code": f"B{run}", "name": f"Fitter {run}", "parent_id": held.ids["above"]},
    )
    new(
        "held",
        "position_assignment",
        {
            "employee_id": held.ids["employee"],
            "position_id": held.ids["position"],
            "assignment_type": "PRIMARY",
            "start_date": day,
        },
    )

    # New asks the record's own five, and who was chosen holds it (D-1979)
    with cast.acting(*HR) as ctx:
        assert asked_in_new(ctx, "position_assignment") == {
            "employee_id",
            "position_id",
            "assignment_type",
            "start_date",
            "end_date",
        }
        saved = ctx.db.get(kind("position_assignment").model, UUID(held.ids["held"]))
        assert str(saved.employee_id) == held.ids["employee"]
        assert str(saved.position_id) == held.ids["position"]

    # who reports to whom: somebody in the position above, and each one's page
    above = cast.person("recorded lead")
    with cast.acting(*HR) as ctx:
        address = reached_at(ctx, above)
    new(
        "lead",
        "employee",
        {"contact": address, "use_them": "on", "joined_on": day},
    )
    new(
        "leads",
        "position_assignment",
        {
            "employee_id": held.ids["lead"],
            "position_id": held.ids["above"],
            "assignment_type": "PRIMARY",
            "start_date": day,
        },
    )
    with cast.acting(*HR) as ctx:
        chart = SECTION.loader(ctx, held.ids["lead"], limit=20, offset=0)
        assert len(chart) == 2, "the person below is not shown under them"
        mine = SECTION.loader(ctx, held.ids["employee"], limit=20, offset=0)
        assert mine[0].text != "Reports to nobody on the staff"

    # the profile moves only by a dated change, applied by the job
    new(
        "move",
        "staff_change",
        {
            "employee_id": held.ids["employee"],
            "from_day": day,
            "designation_id": held.ids["title"],
            "department_id": held.ids["department"],
            "grade_id": held.ids["grade"],
            "note": "",
        },
    )
    cast.run_job("people", "people_leavers")
    new(
        "place",
        "work_place",
        {"name": f"Yard {run}", "position": "6.5,3.3"},
        OFFICER,
    )
    with cast.acting(*HR) as ctx:
        act(
            ctx,
            held,
            f"{key}:place:set",
            "employee",
            "employee",
            "set_work_place",
            values={"at_place": held.ids["place"]},
        )

    of_them = {"employee_id": held.ids["employee"]}
    new(
        "school",
        "qualification",
        of_them | {"kind_of": "Certificate", "subject": "Made-up fibre course"},
    )
    certificate = b"%PDF-1.4\n% made-up certificate\nstartxref\n0\n%%EOF\n"
    school = resource_of("people.qualification")
    assert school is not None
    with cast.acting(*OFFICER) as ctx:
        add_staff_file(ctx, school, UUID(held.ids["school"]), [certificate])
    new(
        "kin",
        "dependant",
        of_them
        | {"name": "Made-up Relative", "relation": "sibling"}
        | {"emergency_contact": "true"},
    )
    new("skill", "competency", {"name": f"Splicing {run}"}, OFFICER)
    new(
        "asked",
        "role_competency",
        {"designation_id": held.ids["title"], "competency_id": held.ids["skill"]},
        OFFICER,
    )
    new(
        "shown",
        "person_competency",
        of_them | {"competency_id": held.ids["skill"], "proof": "Made-up card"},
        OFFICER,
    )
    # the paper that proves it, on that line
    item = resource_of("people.person_competency")
    road = record_files_road()
    assert item is not None and road is not None and road.staff_named is not None
    with cast.acting(*OFFICER) as ctx:
        content = b"%PDF-1.4\n% made-up card\nstartxref\n0\n%%EOF\n"
        add_staff_file(ctx, item, UUID(held.ids["shown"]), [content])
    with cast.acting(*OFFICER) as ctx:
        kept = road.staff_named(ctx, item.code, UUID(held.ids["shown"]))
        assert len(kept) == 1, "the proof is not kept"

    new(
        "asks",
        "job_description",
        {"designation_id": held.ids["title"], "edition": "1", "body": "Splices."},
        OFFICER,
    )
    with cast.acting(*OFFICER) as ctx:
        act(ctx, held, f"{key}:publish", "asks", "job_description", "publish")
    # from their own pages: what was shown is what they say they read
    private = kind("employee_private")
    with cast.outside(OWN, person) as ctx:
        each = next(d for d in private.own_do if d.code == "description_read")
        assert each.shows is not None
        do_own(ctx, private, "description_read", shown=str(each.shows(ctx)))

    # and they hand in a paper of their own on "My details"
    theirs = select(private.model.id).where(
        private.model.employee_id == UUID(held.ids["employee"])
    )
    with cast.outside(OWN, person) as ctx:
        if ctx.db.scalar(theirs) is None:
            do_own(ctx, private, "add_details")
    with cast.outside(OWN, person) as ctx:
        row = ctx.db.scalar(theirs)

        def still(lock: bool) -> None:
            own_files_open(ctx, private, row, lock=lock)

        still(False)
        assert road.add is not None
        made = road.add(ctx, private.code, row, [certificate], still)
        tell_own_file(ctx, private, row, made, added=True)

    # a paper HR keeps on the record itself: only who may see private details
    # reads it back
    staff = resource_of("people.employee")
    assert staff is not None and road.staff_take is not None
    record = UUID(held.ids["employee"])
    with cast.acting(*HR) as ctx:
        add_staff_file(ctx, staff, record, [certificate])
    with cast.acting(*HR) as ctx:
        ((paper, _, _),) = road.staff_named(ctx, staff.code, record)
        assert road.staff_take(ctx, staff.code, record, paper).status_code == 200
    with cast.acting(*OFFICER) as ctx:
        assert road.staff_named(ctx, staff.code, record) == []
        assert road.staff_take(ctx, staff.code, record, paper).status_code == 404

    with cast.acting(*HR) as ctx:
        kept_as = ctx.db.get(
            kind("employee").model,
            UUID(held.ids["employee"]),
            populate_existing=True,
        )
        assert str(kept_as.designation_id) == held.ids["title"]
        assert str(kept_as.department_id) == held.ids["department"]
        assert str(kept_as.grade_id) == held.ids["grade"]
        assert str(kept_as.work_place_id) == held.ids["place"]
        said = ctx.db.scalars(
            select(JobDescriptionRead.description_id).where(
                JobDescriptionRead.employee_id == kept_as.id
            )
        ).all()
        assert said == [UUID(held.ids["asks"])], "not said to be read"
