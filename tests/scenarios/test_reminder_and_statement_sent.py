"""A customer doesn't pay: the debt shows by age, the daily job reminds them,
and finance sends a statement of account. Both arrive at the mail server.
Written new, not run.

Known stop: D-1378, there is no daily insight on what is overdue (stage 5).

Stand-ins: the mail server is made up; the days that pass are told to the
chasing job.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from dotmac_collections import chasing_job, settings
from dotmac_collections.chasing_models import ChasingCase
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.commands import planted
from dotmac_kernel.testing.kind_conformance import World
from dotmac_reporting.access import Viewer
from dotmac_reporting.figures import reports_for, run_report
from sqlalchemy import select

from tests.scenarios.invoiced import invoiced
from tests.scenarios.journey import Held, act
from tests.scenarios.outgoing_mail import mail_server
from tests.scenarios.people import Cast

_BOSS = ("first administrator", "staff")
_CLERK = ("receivables", "receivables_clerk")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E15")
def test_a_debtor_is_reminded_and_sent_a_statement(
    cast: Cast, database: dict[str, str]
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    address = f"owes-{held.run[:8]}@example.com"
    # an invoice typed and issued, nothing paid: 100.00 and its VAT of 7.5%
    invoiced(cast, held, key, "postpaid", email=address)
    account = UUID(held.ids["account_of_customer"])
    held.ids["account"] = str(account)

    with mail_server(cast, database) as mail:
        with cast.acting(*_BOSS) as ctx:
            upsert_by_key(
                ctx.db,
                settings.ON.domain,
                settings.ON.key,
                "true",
                tenant_id=ctx.tenant_id,
            )
        at_ten = datetime.now(UTC).replace(hour=10, minute=0, second=0, microsecond=0)
        with planted(chasing_job, "_now", lambda _db: at_ten + timedelta(days=10)):
            cast.run_job("collections", "chase_overdue")
        reminders = [one for one in mail.deliver() if one.address == address]
        assert reminders, "the reminder did not leave"
        assert any("107.50" in one.text for one in reminders), reminders

        with cast.acting(*_CLERK) as ctx:
            case = ctx.db.scalars(
                select(ChasingCase).where(
                    ChasingCase.tenant_id == ctx.tenant_id,
                    ChasingCase.account_id == account,
                )
            ).one()
            assert case.closed_on is None, "nothing was paid"
            viewer = Viewer(ctx.actor.id, ctx.can, "staff")
            offered = {item.code: item for item in reports_for(viewer)}
            figures = run_report(
                ctx.db,
                scope=TenantScope(ctx.tenant_id),
                viewer=viewer,
                shape=offered["billing.customer_ageing"].shape,
                now=datetime.now(UTC),
            )
            assert "107.5" in str(figures), "the debt is not in the ageing"

        with cast.acting(*_CLERK) as ctx:
            day = ctx.now.date()
        days = {"first_day": day.replace(day=1).isoformat(), "last_day": str(day)}
        for step in ("statement_pdf", "statement_send"):
            with cast.acting(*_CLERK) as ctx:
                act(
                    ctx,
                    held,
                    f"{key}:{step}",
                    "account",
                    "billing_account",
                    step,
                    values=days,
                )
        statements = [one for one in mail.deliver() if one.address == address]
        assert len(statements) == 1, statements
