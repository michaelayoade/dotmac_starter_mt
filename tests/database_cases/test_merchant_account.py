"""One merchant account per provider on PostgreSQL (D-2061, point 8). Written,
never run.

Modules: payments, billing, money flows, banking, accounting.
"""

from __future__ import annotations

from uuid import uuid4

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_payments import account_answer, account_question_open

from tests.database_cases.shared import Press, at_once, needs
from tests.database_cases.test_payout_twice import _company
from tests.scenarios.people import Cast


@pytest.fixture(autouse=True)
def composed() -> None:
    needs("payments", "billing", "money_flows", "banking", "accounting")


def test_two_connections_at_once_make_one_account(cast: Cast) -> None:
    """Each thinks it is the first: one is, the other is asked."""
    made = _company(cast)

    def seen(connection):  # type: ignore[no-untyped-def]
        def work(ctx):  # type: ignore[no-untyped-def]
            return account_answer(
                ctx.db,
                scope=TenantScope(ctx.tenant_id),
                provider="PAYSTACK",
                connection_id=connection,
                mark="k",
                first=True,
            )

        return work

    first, second, waited = at_once(
        cast,
        Press(made.admin, made.rights, seen(uuid4())),
        Press(made.other, made.rights, seen(uuid4())),
    )
    assert waited, "the two never met: nothing is proven"
    assert first.error is None and second.error is None, (first, second)
    assert sorted([first.value, second.value]) == ["", "same"]
    with cast.staff(made.admin, made.rights) as ctx:
        scope = TenantScope(ctx.tenant_id)
        assert account_question_open(ctx.db, scope=scope, provider="PAYSTACK")
