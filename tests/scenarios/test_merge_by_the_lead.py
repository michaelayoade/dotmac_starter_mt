"""The Customer service lead merges a customer into another customer's contact
person; the Administrator may not; and of somebody on the staff the lead is
told only that their rights do not cover it (D-1528). Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from uuid import UUID, uuid4

import pytest
from dotmac_customers.contracts import CustomerCategory
from dotmac_customers.lists import LIST_SPEC
from dotmac_customers.models import CustomerAccount, CustomerContact
from dotmac_customers.pages import CONTACTS
from dotmac_kernel.list_action import run_action
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.testing.kind_conformance import World
from dotmac_party import lists as party_lists
from dotmac_party import openers
from dotmac_people.contracts import EmployeeStatus
from dotmac_people.models import Employee

from tests.scenarios.people import Cast

_LEAD = ("lead", "supervisor")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _customer(cast: Cast, run: str, name: str) -> tuple[str, UUID]:
    """A customer added by an agent: the account and the person."""
    with cast.acting("agent", "agent") as ctx:
        account = run_action(
            ctx,
            LIST_SPEC,
            "create",
            "",
            {
                "kind": "person",
                "category": next(iter(CustomerCategory)).value,
                "first_name": "Walk",
                "last_name": f"{name} {run[:8]}",
                "confirmed_new": "true",
            },
            None,
            key=f"walk:{run}:{name}",
        ).record_id
    with cast.acting("agent", "agent") as ctx:
        return str(account), ctx.db.get(CustomerAccount, UUID(str(account))).party_id


def _contact(cast: Cast, run: str, account: str, name: str) -> UUID:
    with cast.acting("agent", "agent") as ctx:
        contact = run_action(
            ctx,
            CONTACTS.declared.spec,
            "create",
            "",
            {
                "customer": account,
                "first_name": "Walk",
                "last_name": f"{name} {run[:8]}",
                "email": f"{name.lower()}-{run[:8]}@example.com",
                "confirmed_new": "true",
            },
            None,
            key=f"walk:{run}:{name}",
        ).record_id
    with cast.acting("agent", "agent") as ctx:
        return ctx.db.get(CustomerContact, UUID(str(contact))).party_id


def _merge(ctx: ListContext, drop: UUID, keep: UUID, key: str) -> None:
    doubles = party_lists.DOUBLES.declared.spec
    version = doubles.version
    run_action(
        ctx,
        doubles,
        "merge",
        str(drop),
        {"keep": str(keep), "why": "Kept twice"},
        version.read(ctx, str(drop)) if version else None,
        key=key,
    )


def test_who_merges_a_customer(cast: Cast) -> None:
    run = uuid4().hex
    # what the page looks up: `cast.acting` hands over every right held, so the
    # walk below would not show a right the page never asks about
    assert {"customers.manage", "people.employee.change"} <= openers.opening_rights()
    account, _ = _customer(cast, run, "Other")
    _, visited = _customer(cast, run, "Visited")
    kept = _contact(cast, run, account, "Visited")
    with cast.acting("administrator", "admin") as ctx:
        with pytest.raises(ActionRefused) as refused:
            _merge(ctx, visited, kept, f"walk:{run}:admin")
        assert refused.value.reason == party_lists._RIGHTS.message_id

    # a colleague who is a customer too
    _, colleague = _customer(cast, run, "Colleague")
    # the staff record is set up beside the pages: the case is about the merge
    with cast.staff("setting up", frozenset()) as ctx:
        ctx.db.add(
            Employee(
                tenant_id=ctx.tenant_id,
                party_id=colleague,
                employee_code=uuid4().hex[:12],
                date_of_joining=date.today(),
                status=EmployeeStatus.ACTIVE,
            )
        )
        ctx.db.flush()
    spare = _contact(cast, run, account, "Colleague")
    with cast.acting(*_LEAD) as ctx:
        shown = party_lists._merge_shown(ctx, str(spare), {"keep": str(colleague)})
        assert shown.rows == (
            (
                party_lists._FATES["stops"].default,
                party_lists._RIGHTS.default,
                "",
            ),
        ), "the preview says more about somebody on the staff"
        with pytest.raises(ActionRefused) as refused:
            _merge(ctx, spare, colleague, f"walk:{run}:staff")
        assert refused.value.reason == party_lists._RIGHTS.message_id

    with cast.acting(*_LEAD) as ctx:
        _merge(ctx, visited, kept, f"walk:{run}:lead")
    with cast.acting(*_LEAD) as ctx:
        assert ctx.db.get(CustomerAccount, UUID(account)) is not None
        moved = ctx.db.query(CustomerAccount).filter_by(party_id=kept).count()
        assert moved == 1, "the account did not go to the one who stays"
