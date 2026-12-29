"""D-896 and D-959: VAT sent to the books application and filed here at the
same moment. Written, never run.

The rule: each entry of the tax register goes exactly once, into a return filed
here or into what is sent. Two shapes, each with the sender first and with the
filing first:
- the period's first return is filed while a daily total takes VAT dated before
  the hand-over day;
- a bill is booked late into a filed month, and the corrected return is filed
  while a daily total takes it.

Modules: tax, billing, payables, accounting.
Stand-ins: the daily total (its one call into the register, ``sent.take``), the
day the returns are made (moved to next month, as the VAT walk does) and the
hand-over day, planted without its check.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.commands import planted
from dotmac_tax import returns, sent, service
from dotmac_tax.models import (
    TaxDeterminationSent,
    TaxDeterminationSet,
    TaxReturn,
    TaxReturnLine,
)
from dotmac_tax.settings import (
    RETURN_NEEDS_APPROVAL,
    RETURN_SECOND_PERSON,
    RETURNS_FILED_FROM,
)
from sqlalchemy import select

from tests.database_cases.shared import Press, at_once, needs
from tests.scenarios.journey import Held, carry_out
from tests.scenarios.people import Cast
from tests.scenarios.roles import TAX_OFFICER
from tests.scenarios.test_vat_return import _by_side, _NextMonth, _purchase, _sale

OFFICER = "tax officer"
SENDER = "daily total"


@pytest.fixture(autouse=True)
def composed() -> None:
    needs("tax", "billing", "payables", "accounting")


def _month(cast: Cast) -> tuple[Held, str, UUID]:
    """A sale and a purchase of this month, and the month's period, open."""
    held = Held()
    key = f"case:{held.run}"
    today = datetime.now(UTC).date()
    end = _NextMonth.today() - timedelta(days=1)
    definition = _sale(cast, held, key, _by_side)
    with cast.staff("setup", frozenset()) as ctx:
        for spec in (RETURN_SECOND_PERSON, RETURN_NEEDS_APPROVAL):
            upsert_by_key(
                ctx.db, spec.domain, spec.key, "false", tenant_id=ctx.tenant_id
            )
        period = service.create_filing_obligation(
            ctx.db,
            tenant_id=ctx.tenant_id,
            definition_id=definition,
            obligation_ref=f"P-{held.run[:8]}",
            period_start=today.replace(day=1),
            period_end=end,
            due_on=end + timedelta(days=21),
            taxpayer_ref="made-up",
        ).id
    cast.person(SENDER)
    return held, key, period


def _returns(cast: Cast, period: UUID, status: str) -> UUID:
    with cast.staff(OFFICER, TAX_OFFICER) as ctx:
        return ctx.db.scalars(
            select(TaxReturn.id).where(
                TaxReturn.obligation_id == period, TaxReturn.status == status
            )
        ).one()


def _press(cast: Cast, key: str, ident: UUID, action: str, **more: object) -> None:
    with cast.staff(OFFICER, TAX_OFFICER) as ctx:
        carry_out(ctx, TaxReturn, action, ident, key=f"{key}:{action}:{ident}", **more)


def _ready(cast: Cast, key: str, period: UUID) -> UUID:
    """The period's draft return made and prepared, not filed."""
    with cast.staff(OFFICER, TAX_OFFICER) as ctx:
        with planted(returns, "date", _NextMonth):
            returns.make_return(ctx, period, {})
    ident = _returns(cast, period, "draft")
    _press(cast, key, ident, "prepare")
    return ident


def _hand_over_tomorrow(cast: Cast) -> None:
    with cast.staff("setup", frozenset()) as ctx:
        upsert_by_key(
            ctx.db,
            RETURNS_FILED_FROM.domain,
            RETURNS_FILED_FROM.key,
            (ctx.now.date() + timedelta(days=1)).isoformat(),
            tenant_id=ctx.tenant_id,
        )


def _taking(ctx):  # type: ignore[no-untyped-def]
    return sent.take(
        ctx.db,
        ctx.tenant_id,
        before=ctx.now.date() + timedelta(days=1),
        after=None,
        now=ctx.now,
    )


def _filing(key: str, ident: UUID) -> Callable:
    def work(ctx):  # type: ignore[no-untyped-def]
        carry_out(ctx, TaxReturn, "file", ident, key=f"{key}:file:{ident}")

    return work


def _race(cast: Cast, key: str, ident: UUID, first_is: str) -> None:
    filing = Press(OFFICER, TAX_OFFICER, _filing(key, ident))
    taking = Press(SENDER, frozenset(), _taking)
    order = [taking, filing] if first_is == "send" else [filing, taking]
    first, _, waited = at_once(cast, *order)
    assert waited, "the two never met: nothing is proven"
    assert first.error is None, first


def _each_once(cast: Cast) -> None:
    with cast.staff("setup", frozenset()) as ctx:
        sets = set(
            ctx.db.scalars(
                select(TaxDeterminationSet.id).where(
                    TaxDeterminationSet.tenant_id == ctx.tenant_id
                )
            )
        )
        filed = set(
            ctx.db.scalars(
                select(TaxReturnLine.determination_set_id).where(
                    TaxReturnLine.tenant_id == ctx.tenant_id
                )
            )
        )
        handed = set(
            ctx.db.scalars(
                select(TaxDeterminationSent.determination_set_id).where(
                    TaxDeterminationSent.tenant_id == ctx.tenant_id
                )
            )
        )
    assert not filed & handed, "declared twice"
    assert sets == filed | handed, "declared nowhere"


@pytest.mark.parametrize("first_is", ["send", "file"])
def test_the_first_return_and_a_daily_total(cast: Cast, first_is: str) -> None:
    _, key, period = _month(cast)
    ident = _ready(cast, key, period)
    _hand_over_tomorrow(cast)
    _race(cast, key, ident, first_is)
    _each_once(cast)


@pytest.mark.parametrize("first_is", ["send", "file"])
def test_a_corrected_return_and_a_daily_total(cast: Cast, first_is: str) -> None:
    held, key, period = _month(cast)
    ident = _ready(cast, key, period)
    _press(cast, key, ident, "file")
    _purchase(cast, held, f"{key}:late")
    _press(cast, key, ident, "correct", values={"why": "A bill came late"})
    corrected = _ready(cast, key, period)
    _hand_over_tomorrow(cast)
    _race(cast, key, corrected, first_is)
    _each_once(cast)
