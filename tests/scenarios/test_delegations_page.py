"""Who manages delegations sees and ends a colleague's on the page; a plain
reader sees only their own (D-1454). Written new, not run."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date, timedelta
from uuid import UUID, uuid4

import pytest
from dotmac_approvals.manage import DELEGATION_LIST
from dotmac_approvals.models import ApprovalDelegation
from dotmac_kernel.list_action import run_action
from dotmac_kernel.testing.kind_conformance import World

from tests.scenarios.live_page import as_page
from tests.scenarios.people import Cast


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _recorded(cast: Cast) -> str:
    """A colleague's delegation to another, as it stands on the books."""
    giver = cast.hired("giver", "team_lead")
    taker = cast.hired("taker", "team_lead")
    with cast.acting("giver", "team_lead") as ctx:
        row = ApprovalDelegation(
            tenant_id=ctx.tenant_id,
            from_person=giver,
            to_person=taker,
            starts_on=date.today(),
            ends_on=date.today() + timedelta(days=7),
            created_by=giver,
        )
        ctx.db.add(row)
        ctx.db.flush()
        return str(row.id)


def test_the_manager_ends_a_colleagues_on_the_page(cast: Cast) -> None:
    held = _recorded(cast)
    spec = DELEGATION_LIST
    with cast.acting("boss", "admin") as ctx:
        page = as_page(ctx, spec)
        assert held in spec.reader.records(page, [held])
        run_action(
            page,
            spec,
            "end",
            held,
            {},
            spec.version.read(page, held),
            key=f"end:{uuid4().hex}",
        )
        assert page.db.get(ApprovalDelegation, UUID(held)).revoked_at is not None


def test_another_person_does_not_see_it(cast: Cast) -> None:
    held = _recorded(cast)
    with cast.acting("other", "team_lead") as ctx:
        page = as_page(ctx, DELEGATION_LIST)
        assert not DELEGATION_LIST.reader.records(page, [held])
