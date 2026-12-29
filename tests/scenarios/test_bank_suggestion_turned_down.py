"""A person says a suggestion for a bank line is not it: it is not offered
again, and can be offered again on purpose. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from uuid import UUID

import pytest
from dotmac_banking.commands import accept_match
from dotmac_banking.contracts import MatchInput
from dotmac_banking.matching import _accept, candidates
from dotmac_banking.models import BankStatementLine
from dotmac_billing.models import BillingAccount
from dotmac_kernel.audit_record import job_run
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.testing.commands import refused_saying
from dotmac_kernel.testing.kind_conformance import World
from dotmac_kernel.web_surfaces import STAFF

from tests.scenarios.invoiced import TOTAL, invoiced
from tests.scenarios.journey import Held, carry_out
from tests.scenarios.people import Cast
from tests.scenarios.test_transfer_proof import statement_line

_JOB = "banking.exact_matching"


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E27")
def test_a_turned_down_suggestion_stays_away(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    invoiced(cast, held, key, "postpaid")
    line_id = statement_line(cast, held, key)
    with cast.acting("receivables", "receivables_clerk") as ctx:
        carry_out(
            ctx,
            BillingAccount,
            "record_payment",
            UUID(held.ids["account_of_customer"]),
            key=f"{key}:paid",
            values={
                "amount": TOTAL,
                "paid_on": datetime.now(UTC).date().isoformat(),
                "reference": held.ids["bank_reference"],
                "paid_into": "not known",
            },
        )

    def offered() -> int:
        with cast.acting("reconciler", "accountant") as ctx:
            line = ctx.db.get(BankStatementLine, line_id)
            return len(candidates(ctx.db, ctx.tenant_id, line))

    assert offered() == 1

    def press(action: str, once: str) -> None:
        """The page's own button, by the road a person's press takes."""
        with cast.acting("reconciler", "accountant") as ctx:
            carry_out(ctx, BankStatementLine, action, line_id, key=f"{key}:{once}")

    press("turn_down", "no")
    assert offered() == 0
    with refused_saying("Nothing is suggested for this line."):
        press("match", "none-left")

    press("offer_again", "again")
    assert offered() == 1
    # turned down once more: it is done, not passed over as done already
    press("turn_down", "no-again")
    assert offered() == 0
    press("offer_again", "again-2")

    # the exact job read the money just before the person turned it down
    with cast.acting("reconciler", "accountant") as ctx:
        line = ctx.db.get(BankStatementLine, line_id)
        read = candidates(ctx.db, ctx.tenant_id, line)
    press("turn_down", "while-the-job-runs")
    with (
        cast.acting("reconciler", "accountant") as ctx,
        job_run(_JOB),
        pytest.raises(ConflictError),
    ):
        job = ListContext(
            ctx.db, ctx.tenant_id, None, _JOB, datetime.now(UTC), audience=STAFF
        )
        line = ctx.db.get(BankStatementLine, line_id)
        _accept(job, line, read, accept_match, MatchInput)
    press("offer_again", "again-3")

    press("match", "match")
    with cast.acting("reconciler", "accountant") as ctx:
        line = ctx.db.get(BankStatementLine, line_id)
        ctx.db.refresh(line)
        assert line.is_matched
    # a matched line has nothing left to turn down
    with refused_saying("This line is matched already."):
        press("turn_down", "too-late")
