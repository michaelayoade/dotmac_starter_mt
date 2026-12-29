"""Somebody is taken on, and at the end of the month reads their own payslip and
has the money. Everybody is hired with a role of the pack; the settings are said
on their settings pages.

A second press of a done step of the run with a new key is answered as done, so
what is asked then is that nothing moved. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_kernel.branding import reset_brand_cache
from dotmac_kernel.datasets import OWN
from dotmac_kernel.delivery_models import CommunicationDispatch
from dotmac_kernel.doctype_resource import change_own, do_own, give_secret, own_version
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.settings_pages import field_token
from dotmac_kernel.settings_resolver import SettingSpec
from dotmac_kernel.testing.commands import refused_saying
from dotmac_kernel.testing.kind_conformance import World
from dotmac_kernel.testing.money_checks import assert_money_whole
from dotmac_payroll import settings as payroll_settings
from dotmac_payroll.models import PayrollCalculation, PayrollRun
from dotmac_payroll.records import PayAccount, PayPart, Payslip
from dotmac_people.records import Employee
from dotmac_settings_admin import workspace
from dotmac_settings_admin.access import Access
from dotmac_settings_admin.router import may_approve
from dotmac_settings_admin.service import Actor
from sqlalchemy import select

from app.example.main import app
from tests.scenarios.books import (
    ACCOUNTANT,
    HEAD,
    open_account,
    open_books_hired,
)
from tests.scenarios.browser import browsers
from tests.scenarios.hired_staff import (
    ADMINISTRATOR,
    HR_MANAGER,
    HR_OFFICER,
    address_of,
)
from tests.scenarios.journey import Held, act, carry_out, kind, make
from tests.scenarios.outgoing_mail import mail_server
from tests.scenarios.pay_forms import OFFICER, agree, assign, component, structure
from tests.scenarios.people import Cast, balance
from tests.scenarios.second_step import chooses_and_signs_in, own_code
from tests.scenarios.staff_browser import mailed_link, signs_in

GROSS = Decimal("100000.00")
TAX = Decimal("7500.00")
NET = GROSS - TAX
NUMBER = "0000000001"
LIST = "/admin/my/records/payroll.payslip"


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


def _says(
    cast: Cast, who: tuple[str, str], spec: SettingSpec[object], value: str
) -> None:
    """One setting, saved on its own page."""
    registry = app.state.settings_page_registry
    page = registry.page_of(str(spec.domain), spec.key)
    box = f"v_{field_token(str(spec.domain), spec.key)}"
    with cast.acting(*who) as ctx:
        tenant = ctx.db.get(Tenant, ctx.tenant_id)
        party = ctx.db.get(Party, UUID(ctx.actor_id))
        workspace.bind(registry)
        words = workspace.Words(
            getattr(app.state, "wording_registry", None), ctx.db, ctx.tenant_id
        )
        saved = workspace.save_page(
            ctx.db,
            tenant,
            party,
            registry,
            page,
            words,
            {
                "version": str(workspace.version_of(ctx.db, ctx.tenant_id, page)),
                "reason": "Said on its page",
                box: value,
            },
            Actor(party_id=party.id, access=Access(registry, ctx.can)),
            may_approve(ctx.db, tenant, party),
        )
        assert saved.saved, f"{spec.key} was not saved"


@pytest.mark.journey("E46", "E57", "E58")
def test_a_new_employee_reads_their_first_payslip(
    cast: Cast, database: dict[str, str], own_address: None
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    first = datetime.now(UTC).date().replace(day=1)
    address = address_of(held, "newcomer")

    open_books_hired(cast, held, f"{key}:books")
    with cast.acting(*ACCOUNTANT) as ctx:
        salaries = open_account(ctx, held, "salaries", "cost", "6000")
        owed = open_account(ctx, held, "salaries_owed", "owed", "2300")
        tax_owed = open_account(ctx, held, "tax_owed", "owed", "2310")
        bank = open_account(ctx, held, "bank", "asset", "1010")
    with cast.acting(*HEAD) as ctx:
        make(
            ctx,
            held,
            f"{key}:bank",
            "bank",
            "bank_account",
            given={"currency_code": "NGN", "cash_account_ref": bank},
        )

    with mail_server(cast, database) as mail, browsers(cast) as another:
        theirs, colleague = another(), another()
        signs_in(cast, held, colleague, "colleague", "staff", mail)

        # 1 and 2. the record, their account, and the first sign-in
        with cast.acting(*HR_OFFICER) as ctx:
            make(
                ctx,
                held,
                f"{key}:employee",
                "employee",
                "employee",
                given={
                    "first_name": "Made-up",
                    "last_name": f"Newcomer {held.run[:8]}",
                    "work_email": address,
                    "joined_on": first.isoformat(),
                },
            )
        code = own_code(cast, ADMINISTRATOR)
        with cast.acting(*ADMINISTRATOR) as ctx:
            act(
                ctx,
                held,
                f"{key}:account",
                "employee",
                "employee",
                "set_up_account",
                own_code=code,
            )
        with cast.acting(*HR_OFFICER) as ctx:
            person = ctx.db.get(Employee, UUID(held.ids["employee"])).party_id
        chooses_and_signs_in(cast, theirs, mailed_link(mail, address), address)
        theirs.open("/admin/staff-work/me")

        # 3. the contract
        reference = f"C-{held.run[:8]}"
        with cast.acting(*HR_OFFICER) as ctx:
            make(
                ctx,
                held,
                f"{key}:contract",
                "contract",
                "employment_contract",
                given={
                    "employee_id": held.ids["employee"],
                    "reference": reference,
                    "starts_on": first.isoformat(),
                },
            )

        # 4. basic pay and one deduction
        component(cast, held, key, "BASIC", "earning", expense="6000")
        component(
            cast, held, key, "TAX", "deduction", owed="2310", owed_to="tax-office"
        )
        structure(cast, held, key, first, "2300", "BASIC", ("TAX", False))
        assign(cast, held, key, person, first)
        for name, amount in (("BASIC", GROSS), ("TAX", TAX)):
            agree(cast, held, key, person, name, str(amount), first, contract=reference)

        # 5. their own salary account; HR's manager approves it
        item = kind("pay_account")
        with cast.outside(OWN, person) as ctx:
            do_own(ctx, kind("payslip"), "add_salary_account")
        with cast.outside(OWN, person) as ctx:
            account = ctx.db.scalars(
                select(PayAccount).where(PayAccount.employee_ref == str(person))
            ).one()
            change_own(
                ctx,
                item,
                account.id,
                {"account_name": "Made-up Newcomer", "bank_code": "000"},
                own_version(account),
            )
            give_secret(ctx, item, account.id, "number_secret_sealed", NUMBER)
            held.ids["pay_account"] = str(account.id)
        page = theirs.open(
            f"/admin/my/records/payroll.pay_account/{held.ids['pay_account']}"
        )
        assert NUMBER not in page.text, "the number is shown"
        assert "Set" in page.text
        with cast.acting(*HR_MANAGER) as ctx:
            carry_out(
                ctx,
                PayAccount,
                "approve_account",
                UUID(held.ids["pay_account"]),
                key=f"{key}:account:ok",
            )

        # 6. the job drafts the month, on the day payroll says
        _says(cast, OFFICER, payroll_settings.DRAFT_DAY, "1")
        _says(cast, OFFICER, payroll_settings.SECOND_PERSON, "true")
        for _ in range(2):
            cast.run_job("payroll", "payroll.draft_month")
        with cast.acting(*OFFICER) as ctx:
            drafted = ctx.db.scalars(
                select(PayrollRun).where(PayrollRun.tenant_id == ctx.tenant_id)
            ).one()
            run = drafted.id
            assert str(drafted.status) == "draft"
            (line,) = ctx.db.scalars(
                select(PayrollCalculation).where(PayrollCalculation.run_id == run)
            ).all()
            assert (
                line.employee_ref,
                line.gross_amount,
                line.deduction_amount,
                line.net_amount,
            ) == (str(person), GROSS, TAX, NET)

        def press(who: tuple[str, str], step: str, once: str = "") -> None:
            with cast.acting(*who) as ctx:
                carry_out(
                    ctx,
                    kind("payroll_run").model,
                    step,
                    run,
                    key=f"{key}:{step}{once}",
                )

        def books(cost: Decimal, salaries_owed: Decimal, taxed: Decimal) -> None:
            with cast.acting(*ACCOUNTANT) as ctx:
                assert balance(ctx, salaries) == cost
                assert balance(ctx, owed) == -salaries_owed
                assert balance(ctx, tax_owed) == -taxed

        # 7 and 8. checked, approved and posted; before that they see nothing
        for who, step in ((OFFICER, "check"), (HR_MANAGER, "approve")):
            press(who, step)
            press(who, step)
        books(Decimal(0), Decimal(0), Decimal(0))
        record = "/records/payroll.payslip/"
        assert record not in theirs.open(LIST).text, "shown too early"
        for once in ("", "", ":again"):
            press(OFFICER, "post", once)
        books(GROSS, NET, TAX)
        with cast.acting(*OFFICER) as ctx:
            slip = ctx.db.scalars(
                select(Payslip).where(Payslip.employee_ref == str(person))
            ).one()
            held.ids["payslip"] = str(slip.id)
            told = ctx.db.scalars(
                select(CommunicationDispatch.address).where(
                    CommunicationDispatch.tenant_id == ctx.tenant_id,
                    CommunicationDispatch.template_provenance
                    == "payroll:payslip_ready",
                )
            ).all()
            assert told == [address], told

        # 9. they read it, and take its PDF
        mine = f"{LIST}/{held.ids['payslip']}"
        assert f"{record}{held.ids['payslip']}" in theirs.open(LIST).text
        page = theirs.open(mine)
        for amount in (GROSS, TAX, NET):
            assert f"{amount:,.2f} NGN" in page.text
        made = theirs.send(page, f"{mine}/pdf")
        assert made.status_code == 200 and made.content.startswith(b"%PDF")

        # 10. a colleague finds nothing
        assert colleague.client.get(mine).status_code == 404
        assert held.ids["payslip"] not in colleague.open(LIST).text

        # 11. the head of finance pays, once
        with cast.acting(*HEAD) as ctx:
            part = ctx.db.scalars(
                select(PayPart.id).where(PayPart.tenant_id == ctx.tenant_id)
            ).one()
        paying = {
            "paid_from": held.ids["bank"],
            "paid_day": datetime.now(UTC).date().isoformat(),
            "reference": "walk",
        }

        def pays(once: str) -> None:
            with cast.acting(*HEAD) as ctx:
                carry_out(
                    ctx,
                    kind("pay_part").model,
                    "hand",
                    part,
                    key=f"{key}:{once}",
                    values=paying,
                )

        pays("paid")
        pays("paid")

        def paid() -> None:
            books(GROSS, Decimal(0), TAX)
            with cast.acting(*ACCOUNTANT) as ctx:
                assert balance(ctx, bank) == -NET

        paid()
        with refused_saying("That part is already paid."):
            pays("paid-again")
        paid()
        with cast.outside(OWN, person) as ctx:
            shown = kind("payslip").own_record(ctx, UUID(held.ids["payslip"]))
            assert dict(shown.figures)["Paid"] == f"{NET:,.2f} NGN"
        with cast.acting(*HEAD) as ctx:
            assert_money_whole(
                ctx.db,
                ctx.tenant_id,
                expected={1, 2, 9, "payroll.payment_unbooked_or_unequal"},
            )
