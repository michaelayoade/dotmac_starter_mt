"""The causes of the steps of openings, applications, offers, a number that
waits and a shift the ending of employment had dropped."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

from dotmac_kernel.lists import ListContext
from dotmac_kernel.models import Party
from dotmac_kernel.testing import samples
from dotmac_kernel.testing.kind_conformance import World, arranged, rights_of_kind
from dotmac_people import ending, number_changes, recruitment, recruitment_public
from dotmac_people.models import Employee
from dotmac_people.number_changes import NUMBERS_WAIT
from dotmac_people.records import (
    EmployeePrivate,
    JobApplication,
    JobOffer,
    JobOpening,
    NumberChange,
    OpeningRecruiter,
    RotaShift,
)
from dotmac_people.settings import RECRUITING, RECRUITMENT_LINK
from sqlalchemy import select

from tests.causes_kit import Recipe, a_person, setting


def _employee(ctx: ListContext, party: UUID | None = None) -> Employee:
    row = Employee(
        tenant_id=ctx.tenant_id,
        party_id=party or a_person(ctx),
        employee_code=f"KIT-{uuid.uuid4().hex[:8]}".upper(),
        date_of_joining=date.today() - timedelta(days=100),
    )
    ctx.db.add(row)
    ctx.db.flush()
    return row


def _opening(ctx: ListContext, closes_on: date | None = None) -> JobOpening:
    row = JobOpening(
        tenant_id=ctx.tenant_id,
        title="Kit",
        places=1,
        status="open",
        public=False,
        closes_on=closes_on,
    )
    with arranged(JobOpening):
        ctx.db.add(row)
        ctx.db.flush()
    return row


def _application(
    ctx: ListContext, status: str, email: str | None = None
) -> JobApplication:
    row = JobApplication(
        tenant_id=ctx.tenant_id,
        opening_id=_opening(ctx).id,
        name="Kit Person",
        email=email or f"{uuid.uuid4().hex}@example.net",
        agreed_on=date.today(),
        agreed_days=365,
        status=status,
    )
    with arranged(JobApplication):
        ctx.db.add(row)
        ctx.db.flush()
    return row


def _offer(ctx: ListContext, application: JobApplication, status: str) -> JobOffer:
    row = JobOffer(
        tenant_id=ctx.tenant_id,
        application_id=application.id,
        starts_on=date.today() + timedelta(days=30),
        valid_until=date.today() + timedelta(days=7),
        status=status,
    )
    with arranged(JobOffer):
        ctx.db.add(row)
        ctx.db.flush()
    return row


def _closing_day_past(world: World) -> str:
    with world.context(world.organisation, frozenset()) as ctx:
        opening = _opening(ctx, closes_on=date.today() - timedelta(days=1))
        recruitment.close_past(ctx.db, ctx.tenant_id, datetime.now(UTC))
        return str(opening.id)


def _by_link(ctx: ListContext, application: JobApplication, choice: str) -> None:
    """What the applicant chooses on their own page."""
    with setting(ctx, RECRUITING, True), setting(ctx, RECRUITMENT_LINK, True):
        recruitment_public._chosen(
            ctx.db, ctx.tenant_id, application.id, {"choice": choice}
        )


def _withdrawn_application(world: World) -> str:
    with world.context(world.organisation, frozenset()) as ctx:
        application = _application(ctx, "new")
        _by_link(ctx, application, "withdraw")
        return str(application.id)


def _answered(word: str) -> Callable[[World], str]:
    def make(world: World) -> str:
        with world.context(world.organisation, frozenset()) as ctx:
            application = _application(ctx, "chosen")
            offer = _offer(ctx, application, "sent")
            _by_link(ctx, application, f"{word}:{offer.id}")
            return str(offer.id)

    return make


def _withdrawn_offer(world: World) -> str:
    """The applicant withdraws the application: its offer goes with it."""
    with world.context(world.organisation, frozenset()) as ctx:
        application = _application(ctx, "chosen")
        offer = _offer(ctx, application, "sent")
        _by_link(ctx, application, "withdraw")
        return str(offer.id)


def _expired(world: World) -> str:
    with world.context(world.organisation, frozenset()) as ctx:
        offer = _offer(ctx, _application(ctx, "chosen"), "sent")
        later = datetime.now(UTC) + timedelta(days=8)
        recruitment.expire_offers(ctx.db, ctx.tenant_id, later)
        return str(offer.id)


def _hired(world: World) -> str:
    """The offer of somebody who works here already is finished."""
    with world.context(world.organisation, frozenset()) as ctx:
        email = f"{uuid.uuid4().hex}@example.net"
        worker = ctx.db.get(Party, a_person(ctx))
        assert worker is not None
        worker.email = email
        _employee(ctx, worker.id)
        application = _application(ctx, "chosen", email)
        offer = _offer(ctx, application, "accepted")
        # only who recruits for the opening may finish it
        recruiter = _employee(ctx)
        ctx.db.add(
            OpeningRecruiter(
                tenant_id=ctx.tenant_id,
                opening_id=application.opening_id,
                employee_id=recruiter.id,
            )
        )
        ctx.db.flush()
        theirs = replace(ctx, actor_id=str(recruiter.party_id))
        with setting(ctx, RECRUITING, True):
            recruitment.on_staff_already(theirs, str(offer.id), {})
        return str(application.id)


def _given_again(world: World) -> str:
    """A number waits for HR; the company stops asking and it is given again."""
    item = samples.resource_of_kind("employee")
    assert item is not None
    put: Any = next(iter(number_changes.OWN_SECRETS.values())).put
    with world.context(world.organisation, rights_of_kind(item)) as ctx:
        private = EmployeePrivate(
            tenant_id=ctx.tenant_id, employee_id=_employee(ctx).id
        )
        ctx.db.add(private)
        ctx.db.flush()
        with setting(ctx, NUMBERS_WAIT, True):
            put(ctx, private.id, "11111111111")
        with setting(ctx, NUMBERS_WAIT, False):
            put(ctx, private.id, "22222222222")
        made = ctx.db.scalar(
            select(NumberChange.id).where(
                NumberChange.employee_id == private.employee_id
            )
        )
        return str(made)


def _ending_moved(world: World) -> str:
    """A published shift the ending had cancelled, which it no longer covers."""
    with world.context(world.organisation, frozenset()) as ctx:
        employee = _employee(ctx)
        starts = datetime.now(UTC) + timedelta(days=3)
        dropped = RotaShift(
            tenant_id=ctx.tenant_id,
            employee_id=employee.id,
            starts_at=starts,
            ends_at=starts + timedelta(hours=8),
            status="cancelled",
            was_published=True,
            dropped_with_ending=True,
        )
        with arranged(RotaShift):
            ctx.db.add(dropped)
            ctx.db.flush()
        ending._bring_back_shifts(ctx.db, employee, None)
        made = ctx.db.scalar(
            select(RotaShift.id).where(
                RotaShift.employee_id == employee.id, RotaShift.id != dropped.id
            )
        )
        assert made is not None, "the shift was not planned again"
        return str(made)


RECIPES: tuple[Recipe, ...] = (
    ("job_opening", "close", "closing_day_past", _closing_day_past),
    ("job_application", "withdraw", "applicant_link", _withdrawn_application),
    ("job_application", "hired", "offer_hired", _hired),
    ("job_offer", "accept", "applicant_link", _answered("accept")),
    ("job_offer", "decline", "applicant_link", _answered("decline")),
    ("job_offer", "withdraw", "applicant_link", _withdrawn_offer),
    ("job_offer", "expire", "answer_day_past", _expired),
    ("number_change", "refuse", "given_again", _given_again),
    ("rota_shift", "publish", "ending_moved", _ending_moved),
)
