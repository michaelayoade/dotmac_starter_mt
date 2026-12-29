"""The month's salary run: drafted by the job on the company's day, thrown away
and prepared again, checked, approved and posted, and each person told their
payslip is ready; and, where payslips are e-mailed, the file goes to the work
address the employee confirmed from their own profile. HR adds the employee and
invites them; the payroll officer runs pay and the HR manager approves it. The
mail server is a stand-in. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from uuid import UUID

import pytest
from dotmac_kernel.branding import reset_brand_cache
from dotmac_kernel.delivery_models import CommunicationDispatch
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World
from dotmac_payroll import settings as payroll_settings
from dotmac_payroll.models import PayrollRun
from dotmac_payroll.records import Payslip
from dotmac_people.models import Employee
from dotmac_people.settings import MAIL_PAYSLIPS
from sqlalchemy import select

from tests.scenarios.books import ACCOUNTANT, open_account, open_books_hired
from tests.scenarios.browser import browsers, said
from tests.scenarios.hired_staff import employed
from tests.scenarios.journey import Held, act, carry_out, kind, make
from tests.scenarios.outgoing_mail import Letter, MailServer, mail_server
from tests.scenarios.pay_forms import OFFICER, agree, assign, component, structure
from tests.scenarios.people import Cast, seen, sees
from tests.scenarios.portal_link import letter
from tests.scenarios.second_step import own_code
from tests.scenarios.staff_browser import mailed_link
from tests.scenarios.test_new_employee import _ACCOUNTS, _last_day
from tests.scenarios.test_sign_in_pages import FIRST, _chooses, _signs_in

ADMINISTRATOR = ("administrator", "admin")
HR = ("hr officer", "hr_officer")
HR_MANAGER = ("hr manager", "hr_manager")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.fixture
def own_address(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Where this installation is reached: the invitation links there."""
    monkeypatch.setenv("BRAND_APP_URL", "https://walk.example.org")
    reset_brand_cache()
    yield
    reset_brand_cache()


def _employed(
    cast: Cast, held: Held, key: str, address: str, joined: str, **more: str
) -> UUID:
    """HR adds them to the staff record, and they are invited to sign in.
    ``more``: what else the New page is told."""
    with cast.acting(*HR) as ctx:
        make(
            ctx,
            held,
            f"{key}:employee",
            "employee",
            "employee",
            given={
                "first_name": "Made-up",
                "last_name": f"Employee {held.run[:8]}",
                "work_email": address,
                "joined_on": joined,
                **more,
            },
        )
    code = own_code(cast, ADMINISTRATOR)
    with cast.acting(*ADMINISTRATOR) as ctx:
        act(
            ctx,
            held,
            f"{key}:invite",
            "employee",
            "employee",
            "invite",
            values={"invite_to": address},
            own_code=code,
        )
    with cast.acting(*HR) as ctx:
        return ctx.db.scalars(
            select(Employee.party_id).where(Employee.id == UUID(held.ids["employee"]))
        ).one()


def _job_drafts(
    cast: Cast, held: Held, key: str, address: str, **more: str
) -> tuple[UUID, UUID]:
    """A company with its books, one employee paid from the first of the month
    and two people for a run; then the month's job. The employee's person and
    the run the job drafted."""
    first = datetime.now(UTC).date().replace(day=1)
    open_books_hired(cast, held, f"{key}:books")
    with cast.acting(*ACCOUNTANT) as ctx:
        for name, (code, group) in _ACCOUNTS.items():
            open_account(ctx, held, name, group, code)
    with cast.acting(*ADMINISTRATOR) as ctx:
        for spec, value in (
            (payroll_settings.DRAFT_DAY, "1"),
            (payroll_settings.TELL_PAYSLIP, "true"),
            (payroll_settings.SECOND_PERSON, "true"),
        ):
            upsert_by_key(
                ctx.db,
                payroll_settings.DOMAIN,
                spec.key,
                value,
                tenant_id=ctx.tenant_id,
            )
    person = _employed(cast, held, key, address, first.isoformat(), **more)
    component(cast, held, key, "BASIC", "earning", expense=_ACCOUNTS["salaries"][0])
    structure(cast, held, key, first, _ACCOUNTS["salaries_owed"][0], "BASIC")
    assign(cast, held, key, person, first)
    agree(cast, held, key, person, "BASIC", "100000.00", first)

    cast.run_job("payroll", "payroll.draft_month")
    with cast.acting(*OFFICER) as ctx:
        drafted = ctx.db.scalars(
            select(PayrollRun).where(PayrollRun.tenant_id == ctx.tenant_id)
        ).one()
        assert (drafted.run_ref, str(drafted.status)) == (f"Pay {first:%Y-%m}", "draft")
        return person, drafted.id


def _press_each(
    cast: Cast, key: str, run: UUID, *presses: tuple[tuple[str, str], str]
) -> None:
    for who, step in presses:
        with cast.acting(*who) as ctx:
            carry_out(ctx, kind("payroll_run").model, step, run, key=f"{key}:{step}")
    with cast.acting(*OFFICER) as ctx:
        assert ctx.db.get(PayrollRun, run).status == "finalized"


@pytest.mark.journey("E57")
def test_a_month_is_drafted_approved_posted_and_told(
    cast: Cast, own_address: None
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    address = f"payslip-{held.run[:8]}@example.com"
    person, run = _job_drafts(cast, held, key, address)
    # nobody made this run: one person checks it and another approves it
    _press_each(
        cast, key, run, (OFFICER, "check"), (HR_MANAGER, "approve"), (OFFICER, "post")
    )
    with cast.acting(*OFFICER) as ctx:
        slip = ctx.db.scalars(
            select(Payslip.id).where(
                Payslip.run_id == run, Payslip.employee_ref == str(person)
            )
        ).one()
        told = ctx.db.scalars(
            select(CommunicationDispatch.address).where(
                CommunicationDispatch.tenant_id == ctx.tenant_id,
                CommunicationDispatch.template_provenance == "payroll:payslip_ready",
            )
        ).all()
        assert told == [address], told
    with cast.outside("own", person) as ctx:
        sees(ctx, "payslip", str(slip))


@pytest.mark.journey("E57")
def test_a_draft_thrown_away_stays_away_and_one_made_by_hand_is_paid(
    cast: Cast, own_address: None
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    first = datetime.now(UTC).date().replace(day=1)
    address = f"payslip-{held.run[:8]}@example.com"
    _, drafted_id = _job_drafts(cast, held, key, address)
    # thrown away and prepared again; the job brings no cancelled draft back
    with cast.acting(*OFFICER) as ctx:
        carry_out(
            ctx,
            kind("payroll_run").model,
            "cancel",
            drafted_id,
            key=f"{key}:cancel",
            reason="A made-up correction",
        )
    cast.run_job("payroll", "payroll.draft_month")
    with cast.acting(*OFFICER) as ctx:
        assert len(ctx.db.scalars(select(PayrollRun.id)).all()) == 1
        make(
            ctx,
            held,
            f"{key}:run",
            "run",
            "payroll_run",
            given={
                "run_name": f"Salaries {held.run[:8]}",
                "first_day_paid": first.isoformat(),
                "last_day_paid": _last_day(first).isoformat(),
                "pay_currency": "NGN",
            },
        )
    # the officer made it: the HR manager approves it, and nothing to check
    _press_each(
        cast, key, UUID(held.ids["run"]), (HR_MANAGER, "approve"), (OFFICER, "post")
    )


def _files(mail: MailServer) -> list[Letter]:
    """Of what leaves now, the letters that carry a file."""
    return [one for one in mail.deliver() if one.files]


@pytest.mark.journey("E57")
def test_the_payslip_file_reaches_the_address_its_owner_confirmed(
    cast: Cast, database: dict[str, str], own_address: None
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    first = datetime.now(UTC).date().replace(day=1)
    address = f"payslip-{held.run[:8]}@example.com"
    with mail_server(cast, database) as mail, browsers(cast) as another:
        # the employer records it as their work mailbox
        person, run = _job_drafts(cast, held, key, address, their_mailbox="true")
        mine = another()
        _chooses(mine, mailed_link(mail, address), FIRST)
        assert _signs_in(mine, address, FIRST).status_code == 303  # type: ignore[attr-defined]
        with cast.acting(*ADMINISTRATOR) as ctx:
            upsert_by_key(
                ctx.db,
                MAIL_PAYSLIPS.domain,
                MAIL_PAYSLIPS.key,
                "true",
                tenant_id=ctx.tenant_id,
            )
        _press_each(
            cast,
            key,
            run,
            (OFFICER, "check"),
            (HR_MANAGER, "approve"),
            (OFFICER, "post"),
        )

        # recorded by the employer only: no file goes there yet
        cast.run_job("people", "people_leavers")
        assert _files(mail) == [], "sent before they confirmed the address"

        # their own profile: the address, then the code mailed to it
        asked = mine.send(
            mine.open("/admin/account"),
            "/admin/account/address",
            channel="email",
            address=address,
            password=FIRST,
        )
        code = letter(mail, address, r"Your code: ([0-9]{6})")
        done = mine.send(asked, "/admin/account/address/code", code=code)
        assert said(done, "Address confirmed."), "not confirmed"

        cast.run_job("people", "people_leavers")
        (sent,) = _files(mail)
        name = f"payslip-{first}-{_last_day(first)}.pdf"
        assert (sent.address, [n for n, _ in sent.files]) == (address, [name])
        assert sent.files[0][1].startswith(b"%PDF"), "not the payslip's file"
        cast.run_job("people", "people_leavers")
        assert _files(mail) == [], "sent twice"

    with cast.acting(*OFFICER) as ctx:
        slip = ctx.db.scalars(
            select(Payslip.id).where(
                Payslip.run_id == run, Payslip.employee_ref == str(person)
            )
        ).one()
    with cast.outside("own", person) as ctx:
        sees(ctx, "payslip", str(slip))
    colleague = employed(cast, held, key, "colleague")
    with cast.outside("own", colleague) as ctx:
        assert seen(ctx, "payslip", str(slip)) is None, "somebody else's payslip"
