"""From an opening to the first working day: the opening, an application, the
interview, the offer, the hire, the invitation, a password and the first
sign-in. The recruiter is HR's officer, on the staff; the account is set up by
the administrator. Each holds what the standard pack gives the role.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from uuid import UUID

import pytest
from dotmac_kernel.models import Party
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World
from dotmac_people import settings as people_settings

from tests.scenarios.browser import browsers
from tests.scenarios.hired_staff import ADMINISTRATOR, employed, own_address
from tests.scenarios.journey import Held, act, kind, make
from tests.scenarios.outgoing_mail import mail_server
from tests.scenarios.people import Cast, pressable
from tests.scenarios.second_step import own_code
from tests.scenarios.staff_browser import chooses_and_signs_in, mailed_link

#: HR's officer, on the staff: who makes an opening recruits for it.
_RECRUITER = ("recruiter", "hr_officer")

__all__ = ["own_address"]


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E45")
def test_somebody_is_hired_from_an_opening(
    cast: Cast, database: dict[str, str], own_address: None
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    me = employed(cast, held, key, "recruiter")
    cast.known(_RECRUITER[0], me, _RECRUITER[1])

    with cast.acting(*_RECRUITER) as ctx:
        upsert_by_key(
            ctx.db,
            people_settings.DOMAIN,
            people_settings.RECRUITING.key,
            "true",
            tenant_id=ctx.tenant_id,
        )
        today = ctx.now.date()

    def new(name: str, code: str, given: dict[str, str]) -> None:
        with cast.acting(*_RECRUITER) as ctx:
            make(ctx, held, f"{key}:{name}", name, code, given=given)

    def press(name: str, code: str, action: str) -> None:
        with cast.acting(*_RECRUITER) as ctx:
            act(ctx, held, f"{key}:{name}:{action}", name, code, action)

    new(
        "opening",
        "job_opening",
        {
            "title": "Made-up buyer",
            "places": "1",
            "closes_on": (today + timedelta(days=30)).isoformat(),
        },
    )
    press("opening", "job_opening", "open")
    new(
        "application",
        "job_application",
        {
            "opening_id": held.ids["opening"],
            "name": "Made-up Joiner",
            "email": f"joiner-{held.run[:8]}@example.test",
        },
    )
    press("application", "job_application", "shortlist")
    press("application", "job_application", "interview")
    new(
        "interview",
        "interview",
        {"application_id": held.ids["application"], "on_day": today.isoformat()},
    )
    new(
        "seat",
        "interviewer",
        {
            "interview_id": held.ids["interview"],
            "employee_id": held.ids["recruiter"],
        },
    )
    press("interview", "interview", "held")
    press("application", "job_application", "choose")
    new(
        "offer",
        "job_offer",
        {"application_id": held.ids["application"], "starts_on": today.isoformat()},
    )
    press("offer", "job_offer", "send")
    press("offer", "job_offer", "accept")
    with cast.acting(*_RECRUITER) as ctx:
        act(
            ctx,
            held,
            f"{key}:hire",
            "offer",
            "job_offer",
            "hire",
            values={"staff_number": held.run[:10]},
        )

    with cast.acting(*_RECRUITER) as ctx:
        application = ctx.db.get(
            kind("job_application").model,
            UUID(held.ids["application"]),
            populate_existing=True,
        )
        assert application.status == "hired"
        employee = ctx.db.get(kind("employee").model, application.employee_id)
        assert employee.date_of_joining == today
        hired = employee.party_id
        # kept here: the row can't be read once its session is closed
        held.ids["hired"] = str(application.employee_id)
    with cast.acting(*ADMINISTRATOR) as ctx:
        offered = pressable(ctx, "employee", held.ids["hired"])
        assert "set_up_account" in offered, "nobody can set up their account"

    address = f"joiner-{held.run[:8]}@example.test"
    with mail_server(cast, database) as mail, browsers(cast) as another:
        code = own_code(cast, ADMINISTRATOR)
        with cast.acting(*ADMINISTRATOR) as ctx:
            act(
                ctx,
                held,
                f"{key}:account",
                "hired",
                "employee",
                "set_up_account",
                own_code=code,
            )
        with cast.acting(*_RECRUITER) as ctx:
            assert ctx.db.get(Party, hired).email == address
        # the link from their letter, a password and the first sign-in, on
        # the sign-in page
        theirs = another()
        chooses_and_signs_in(cast, theirs, mailed_link(mail, address), address)
        theirs.open("/admin/staff-work/me")
