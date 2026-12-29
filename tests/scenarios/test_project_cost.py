"""What a project has cost against its budget: each approved hour at the rate of
its day, and the claims made on it. Who may not see a cost gets no "Left"
figure. Then how much of a person's time went to projects, and a passed deadline
told once. Hours are not booked: payroll books the wages. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date, timedelta
from types import SimpleNamespace
from uuid import UUID

import pytest
from dotmac_accounting.models import JournalEntry
from dotmac_expenses import approval
from dotmac_expenses.models import ExpenseClaim, ExpenseClaimLine
from dotmac_expenses.money_settings import OWED_ACCOUNT
from dotmac_kernel.contributions import active_contributions
from dotmac_kernel.datasets import OWN
from dotmac_kernel.doctype_resource import save, save_parts
from dotmac_kernel.lists import ListContext
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World
from dotmac_projects.contracts import COSTS_POINT, HOURS_COST_PERMISSION
from dotmac_projects.costs import project_money
from dotmac_projects.team_time import LIST as TEAM_TIME
from dotmac_template_studio.models import NoticeMessage
from sqlalchemy import func, select

from app.example.main import app  # noqa: F401  (connects the rates to projects)
from tests.scenarios.company import reporting_line
from tests.scenarios.expense_walking import company
from tests.scenarios.hired_staff import HR_MANAGER
from tests.scenarios.journey import act, carry_out, kind, make
from tests.scenarios.people import Cast
from tests.scenarios.roles import SETUP
from tests.scenarios.test_expense_own_pages import _add_file
from tests.scenarios.test_project_time import RIGHTS

_RATES = frozenset(
    {
        "people.job_title.read",
        "people.job_title.change",
        "people.hour_rate.read",
        "people.hour_rate.change",
    }
)


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E70")
def test_hours_and_claims_against_a_budget(cast: Cast) -> None:
    at = company(cast, accounts={"owed": "owed"}, settings={"owed": OWED_ACCOUNT})
    held, key = at.held, at.key
    line = reporting_line(
        cast, held, f"{key}:team", ("worker", "staff"), ("project lead", "staff")
    )
    worker, lead = line["worker"], line["project lead"]
    with cast.staff("setup", SETUP) as ctx:
        last_year = ctx.now.year - 1
    june, july = date(last_year, 6, 30), date(last_year, 7, 1)

    with cast.staff("hr", _RATES) as ctx:
        make(
            ctx,
            held,
            f"{key}:title",
            "title",
            "job_title",
            given={"code": held.run[:8], "name": f"Fitter {held.run[:8]}"},
        )
        for name, first, rate in (
            ("rate:january", date(last_year, 1, 1), "5000"),
            ("rate:july", july, "6000"),
        ):
            make(
                ctx,
                held,
                f"{key}:{name}",
                name,
                "hour_rate",
                given={
                    "designation_id": held.ids["title"],
                    "grade_id": "",
                    "from_day": first.isoformat(),
                    "rate": rate,
                    "currency_code": "NGN",
                },
            )
    with cast.acting(*HR_MANAGER) as ctx:
        make(
            ctx,
            held,
            f"{key}:titled",
            "titled",
            "staff_change",
            given={
                "employee_id": held.ids["line:worker:employee"],
                "from_day": ctx.now.date().isoformat(),
                "designation_id": held.ids["title"],
                "department_id": "",
                "grade_id": "",
                "note": "",
            },
        )
    cast.run_job("people", "people_leavers")

    everything = RIGHTS | {
        part.target.right  # type: ignore[attr-defined]
        for part in active_contributions(COSTS_POINT)
    }
    with cast.staff("project lead", everything) as ctx:
        make(
            ctx,
            held,
            f"{key}:project",
            "project",
            "project",
            given={
                "code": f"P{held.run[:6]}",
                "name": "Made-up fit-out",
                "owner_id": str(lead),
                "template_id": "",
                "project_type_id": "",
                "customer_id": "",
                "about_id": "",
                "budget_currency": "NGN",
                "budget_amount": "50000",
            },
        )
        act(ctx, held, f"{key}:start", "project", "project", "start")
    with cast.staff("project lead", everything) as ctx:
        make(
            ctx,
            held,
            f"{key}:task",
            "task",
            "task",
            given={
                "project_id": held.ids["project"],
                "assignee_id": str(worker),
                "parent_task_id": "",
                "title": "Run the cables",
                "due_at": (ctx.now - timedelta(days=2)).strftime("%Y-%m-%dT%H:%M"),
            },
        )

    def journal() -> int:
        with cast.staff("setup", SETUP) as ctx:
            return ctx.db.scalar(
                select(func.count())
                .select_from(JournalEntry)
                .where(JournalEntry.tenant_id == ctx.tenant_id)
            )

    # who is on the project may name it on a claim of their own
    member = everything | {
        "projects.project_member.read",
        "projects.project_member.change",
    }
    with cast.staff("project lead", member) as ctx:
        make(
            ctx,
            held,
            f"{key}:member",
            "member",
            "project_member",
            given={
                "project_id": held.ids["project"],
                "person_id": str(at.me),
                "role": "Installer",
            },
        )

    booked = journal()

    def noted(who: str, name: str, on: date, hours: str, approve: bool = True) -> None:
        with cast.staff(who, RIGHTS) as ctx:
            make(
                ctx,
                held,
                f"{key}:{name}",
                name,
                "time_entry",
                given={
                    "project_id": held.ids["project"],
                    "task_id": held.ids["task"],
                    "worked_on": on.isoformat(),
                    "hours": hours,
                },
            )
        if approve:
            with cast.staff("project lead", RIGHTS) as ctx:
                act(ctx, held, f"{key}:{name}:yes", name, "time_entry", "approve")

    noted("worker", "june", june, "2")
    noted("worker", "july", july, "3")
    noted("worker", "waiting", july, "1", approve=False)
    # the claimant's job has no rate
    noted("claimant", "unpriced", july, "1")
    assert journal() == booked, "hours were booked"

    # written and handed in from the claimant's own pages
    claim_kind = kind("expense_claim")
    with cast.outside(OWN, at.me) as ctx:
        claim_id = save(
            ctx,
            claim_kind,
            None,
            {"purpose": "Cable ties", "currency_code": "NGN"},
            {},
            None,
            key=f"{key}:claim",
        )
    with cast.outside(OWN, at.me) as ctx:
        line = {
            "category_id": held.ids["category"],
            "description": "Cable ties",
            "expense_date": at.today.isoformat(),
            "claimed_amount": "4000.00",
            "project_id": held.ids["project"],
        }
        save_parts(
            ctx,
            claim_kind,
            claim_id,
            lambda: claim_id,
            {"expense_claim_line": [line]},
            {},
            key=f"{key}:claim-line",
        )
    claim = UUID(claim_id)
    with cast.outside(OWN, at.me) as ctx:
        line_id = ctx.db.scalars(
            select(ExpenseClaimLine.id).where(ExpenseClaimLine.claim_id == claim)
        ).one()
        _add_file(ctx, line_id, "receipt")
    with cast.outside(OWN, at.me) as ctx:
        carry_out(ctx, ExpenseClaim, "submit", claim, key=f"{key}:hand-in")
    at.approve(cast, ExpenseClaim, claim, approval.CLAIM_PROCESS.code)
    assert journal() == booked + 1, "not the claim's booking alone"

    def money(who: str, rights: frozenset[str]) -> dict[str, list[str]]:
        with cast.staff(who, rights) as ctx:
            said: dict[str, list[str]] = {}
            for line in project_money(ctx, held.ids["project"], limit=50, offset=0):
                said.setdefault(line.who, []).append(line.text)
            return said

    said = money("project lead", everything)
    # 2 hours at 5,000 and 3 at 6,000
    assert "NGN 28,000.00" in said["People's hours"], said
    assert "No rate set for 1.00 hours, not counted" in said["People's hours"], said
    assert said["Expense claims"] == ["NGN 4,000.00"], said
    assert said["Left"] == ["NGN 18,000.00"], said

    less = money("onlooker", everything - {HOURS_COST_PERMISSION})
    assert less["Left"] == ["Not shown, you don't see: People's hours"], less
    assert "People's hours" not in less, less

    with cast.staff("project lead", everything) as ctx:
        assert _approved_hours(ctx, worker, june, july) == "5.00"

    def told() -> list[UUID]:
        with cast.staff("setup", SETUP) as ctx:
            return list(
                ctx.db.scalars(
                    select(NoticeMessage.party_id).where(
                        NoticeMessage.tenant_id == ctx.tenant_id,
                        NoticeMessage.notice_code == "projects.deadline_passed",
                    )
                )
            )

    cast.run_job("projects", "tell_deadlines")
    assert told() == [], "told while off"
    with cast.staff("setup", SETUP) as ctx:
        upsert_by_key(
            ctx.db,
            SettingDomain("projects"),
            "deadline.tell",
            "true",
            tenant_id=ctx.tenant_id,
        )
    cast.run_job("projects", "tell_deadlines")
    cast.run_job("projects", "tell_deadlines")
    assert told() == [worker], "not told once"
    assert journal() == booked + 1


def _approved_hours(ctx: ListContext, person: UUID, first: date, last: date) -> str:
    """The person's line on their lead's team-time page, for these days."""
    query = SimpleNamespace(
        filter_value=lambda name: f"{first.isoformat()}..{last.isoformat()}",
        search="",
        sort_dir="asc",
    )
    rows = TEAM_TIME.reader.rows(ctx, query, limit=50)
    (line,) = [row for row in rows if row["id"] == str(person)]
    return str(line["approved"])
