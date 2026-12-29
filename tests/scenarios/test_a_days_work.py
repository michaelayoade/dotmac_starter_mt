"""Each of the twenty roles of the shipped pack holds what its day's work asks,
does the main action of its day, and is refused one thing past it on the same
road; where the day ends in a decision, it decides on a record somebody else
prepared (``decisions``). A person holds Staff and the role, placed against the
composed app; what the pack lacks shows as a refusal and is never added here.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from dotmac_kernel.doctype_resource import save
from dotmac_kernel.identity_admin import create_tenant_role, ensure_grant
from dotmac_kernel.list_action import ActionForbidden
from dotmac_kernel.permissions import active_permissions
from dotmac_kernel.role_pack import place
from dotmac_kernel.testing import samples
from dotmac_kernel.testing.kind_conformance import World
from dotmac_staff_workspace.packs import standard_pack

from tests.scenarios.decisions import DECISIONS
from tests.scenarios.journey import Held, kind
from tests.scenarios.people import Cast, sees

#: role -> (rights its day asks, the record it must not make)
DAYS: dict[str, tuple[str, str]] = {
    "admin": (
        "access_admin.users.manage access_admin.roles.manage",
        "employee_private",
    ),
    "auditor": ("billing.books.read reporting.period_close.read", "journal"),
    "receivables_clerk": (
        "billing.invoice.issue billing.payment.receive billing.payment.spread",
        "payee",
    ),
    "payables_clerk": (
        "payables.supplier_bill.change payables.supplier_payment.change",
        "supplier_refund",
    ),
    "accountant": (
        "accounting.journal.post banking.statement.match "
        "banking.reconciliation.prepare",
        "supplier_refund",
    ),
    "head_of_finance": (
        "accounting.journal.approve accounting.period.close "
        "payables.supplier_payment.approve",
        "device_change",
    ),
    "payroll": (
        "payroll.pay_rate.change people.payslip_link.open",
        "bank_account",
    ),
    "purchasing": (
        "procurement.purchase_order.change procurement.quote_request.publish",
        "supplier_refund",
    ),
    "stores": (
        "inventory.stock_movement.book procurement.goods_receipt.accept",
        "supplier_bill",
    ),
    "hr_officer": (
        "people.employee.change people.contract.change people.leave.change",
        "bank_account",
    ),
    "hr_manager": ("people.leave.approve people.employee.end", "journal"),
    "team_lead": (
        "people.leave.approve people.attendance.approve projects.time.approve",
        "employee",
    ),
    "agent": ("ticketing.work customers.manage inbox.work", "invoice_draft"),
    "supervisor": (
        "ticketing.administer inbox_operations.supervisor.override",
        "journal",
    ),
    "sales": ("sales.lead.change sales.quote.send sales.order.change", "plan"),
    "commercial_manager": (
        "sales.quote.discount subscriptions.plan.price campaigns.campaign.change",
        "journal",
    ),
    "network_operator": (
        "network_control.device_change.change ipam.ip_address.change "
        "network_assurance.incident.change",
        "invoice_draft",
    ),
    "network_manager": (
        "network_control.device_change.approve network_inventory.network_device.change",
        "employee",
    ),
    "planner": (
        "projects.project.change work_orders.visit.change workforce.shift.change",
        "invoice_draft",
    ),
    "field_technician": (
        "work_orders.visit.change work_orders.material.book",
        "device_change",
    ),
}


#: role -> the record its day's main action makes, by the declared create
#: action. The auditor's day is reading; the administrator adds a person.
MAKES = {
    "auditor": "journal",
    "receivables_clerk": "billing_account",
    "payables_clerk": "supplier_bill",
    "accountant": "journal",
    "head_of_finance": "bank_account",
    "payroll": "pay_rate",
    "purchasing": "purchase_order",
    "stores": "material_request",
    "hr_officer": "employee",
    "hr_manager": "job_title",
    "team_lead": "task",
    "agent": "ticket",
    "supervisor": "ticket",
    "sales": "lead",
    "commercial_manager": "campaign",
    "network_operator": "incident",
    "network_manager": "network_device",
    "planner": "project",
    "field_technician": "visit",
}


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def test_every_role_of_the_pack_has_its_day() -> None:
    assert set(DAYS) == {role.slug for role in standard_pack().roles} - {"staff"}


def _sample(cast: Cast, code: str) -> tuple[dict[str, str], dict[str, list]]:
    """What the record is told, with the records it links to, made by somebody
    else who holds everything: the role under test is given nothing for it."""
    everything = frozenset(active_permissions().codes())
    item = kind(code)
    with cast.staff("second setting up", everything) as ctx:
        values = samples.values_for(ctx, item)
        lines = {
            line.model.__kind__.code: [samples.line_values(ctx, line, item)]
            for line in item.lines
        }
    return values, lines


def _main_action(cast: Cast, role: str, rights: frozenset[str], held: Held) -> None:
    key = f"walk:{held.run}:main"
    if role == "admin":
        with cast.staff(role, rights) as ctx:
            made = create_tenant_role(
                ctx.db,
                tenant_id=ctx.tenant_id,
                slug=f"walk-{held.run[:8]}",
                name="Walk",
            )
            ensure_grant(
                ctx.db,
                tenant_id=ctx.tenant_id,
                party_id=cast.person("second worker"),
                role_id=made.id,
            )
        return
    code = MAKES[role]
    values, lines = _sample(cast, code)
    if role == "auditor":
        with cast.staff(
            "second setting up", frozenset(active_permissions().codes())
        ) as c:
            record = save(c, kind(code), None, values, lines, None, key=key)
        with cast.staff(role, rights) as ctx:
            sees(ctx, code, record)
        return
    with cast.staff(role, rights) as ctx:
        record = save(ctx, kind(code), None, values, lines, None, key=key)
    with cast.staff(role, rights) as ctx:
        sees(ctx, code, record)


@pytest.mark.journey("E79")
@pytest.mark.parametrize("role", sorted(DAYS))
def test_a_role_does_its_days_work_and_not_more(cast: Cast, role: str) -> None:
    placed = place(standard_pack()).roles
    rights = placed["staff"] | placed[role]
    asked, past = DAYS[role]
    assert set(asked.split()) <= rights, sorted(set(asked.split()) - rights)

    held = Held()
    _main_action(cast, role, rights, held)
    with (
        cast.staff(role, rights) as ctx,
        pytest.raises(ActionForbidden),
    ):
        save(ctx, kind(past), None, {}, {}, None, key=f"walk:{held.run}:past")

    if role in DECISIONS:
        DECISIONS[role](cast, held, f"walk:{held.run}:decides")
