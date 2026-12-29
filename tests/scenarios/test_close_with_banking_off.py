"""Accounting case (finding F1): the company lets an unreconciled bank account
stop the month, and banking is switched off. The month still does not close and
the reason names banking.

An administrator cannot switch banking off here: other modules need it, and it
holds money records. The walk says so on the Modules page, then composes the
start the deployment's own list of switched-off modules would give, which is the
road left, and then a program that has no banking at all.
Written new, not run.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from dotmac_accounting import month_end, month_memory
from dotmac_accounting.models import FiscalPeriod
from dotmac_banking.month import MONTH_RECONCILIATION
from dotmac_kernel import module_choice
from dotmac_kernel.config import settings
from dotmac_kernel.deps import get_platform_db
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.platform_auth import require_platform_web_auth
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from tests.scenarios.books import closing_day, open_account, open_books
from tests.scenarios.journey import Held, carry_out, make
from tests.scenarios.people import Cast
from tests.scenarios.providers import switched_off, without
from tests.scenarios.roles import CONTROLLER, SETUP, TREASURY
from tests.scenarios.test_month_is_closed import _month, _status


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E4")
def test_the_check_is_not_lost_with_the_module(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    day = closing_day()
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
        ledger = open_account(ctx, held, "bank", "asset")
        upsert_by_key(
            ctx.db,
            MONTH_RECONCILIATION.domain,
            MONTH_RECONCILIATION.key,
            "block",
            tenant_id=ctx.tenant_id,
        )
    with cast.staff("treasury", TREASURY) as ctx:
        make(
            ctx,
            held,
            f"{key}:bank",
            "bank",
            "bank_account",
            given={"currency_code": "NGN", "cash_account_ref": ledger},
        )
    with cast.staff("controller", CONTROLLER) as ctx:
        month = UUID(str(ctx.db.scalars(_month(ctx.tenant_id, day)).one().id))
        before = _status(ctx, day)

    def the_month_stays(number: str) -> None:
        with (
            pytest.raises(ConflictError, match="Bank reconciliations not approved"),
            cast.staff("controller", CONTROLLER) as ctx,
        ):
            carry_out(ctx, FiscalPeriod, "close", month, key=f"{key}:{number}")
        with cast.staff("controller", CONTROLLER) as ctx:
            assert _status(ctx, day) == before, f"the month moved, {number}"

    the_month_stays("on")

    # the administrator's road: unticked alone, then with all that needs it
    assert "banking is needed by" in _on_the_modules_page(cast, {"banking"})
    modules = _web().state.assembly_spec.modules
    off = {"banking"}
    while True:
        needed = module_choice.needed_by(modules, off)
        more = {user for code in off for user in needed.get(code, ())} - off
        if not more:
            break
        off |= more
    said = _on_the_modules_page(cast, off)
    assert "banking holds money records and cannot be switched off" in said, said
    the_month_stays("after-the-page")

    # the deployment's list, which the page's refusals do not reach
    with switched_off(*off):
        the_month_stays("off")

    # banking left out of the program altogether: the month says it was not
    # checked and stays, until somebody who may close stops asking, with why
    with without(month_end, month_end.OPEN_POINT):
        with (
            pytest.raises(ConflictError, match="not checked"),
            cast.staff("controller", CONTROLLER) as ctx,
        ):
            carry_out(ctx, FiscalPeriod, "close", month, key=f"{key}:left-out")
        with cast.staff("controller", CONTROLLER) as ctx:
            checks = [code for code, _ in month_memory.options(ctx)]
            assert checks, "nothing keeps that banking had to be asked"
        for number, code in enumerate(checks):
            with cast.staff("controller", CONTROLLER) as ctx:
                carry_out(
                    ctx,
                    FiscalPeriod,
                    "stop_asking",
                    month,
                    key=f"{key}:stop:{number}",
                    values={"check": code, "why": "Banking is not used here"},
                )
        with cast.staff("controller", CONTROLLER) as ctx:
            assert not month_memory.options(ctx)

    # banking restored: the check stands as before, until the company says warn
    the_month_stays("restored")
    with cast.staff("setup", SETUP) as ctx:
        upsert_by_key(
            ctx.db,
            MONTH_RECONCILIATION.domain,
            MONTH_RECONCILIATION.key,
            "warn",
            tenant_id=ctx.tenant_id,
        )
    for action in ("close", "lock"):
        with cast.staff("controller", CONTROLLER) as ctx:
            carry_out(ctx, FiscalPeriod, action, month, key=f"{key}:then-{action}")
    with cast.staff("controller", CONTROLLER) as ctx:
        assert _status(ctx, day) == "LOCKED"


def _web():  # type: ignore[no-untyped-def]
    from app.example.main import app as web

    return web


def _on_the_modules_page(cast: Cast, off: set[str]) -> str:
    """The platform's Modules page, sent with ``off`` unticked: what it answers
    when it refuses."""

    def platform_db() -> Iterator[Session]:
        with Session(cast.admin) as db:
            yield db

    web = _web()
    before = dict(web.dependency_overrides)
    web.dependency_overrides[require_platform_web_auth] = lambda: SimpleNamespace(
        id=uuid4()
    )
    web.dependency_overrides[get_platform_db] = platform_db
    try:
        client = TestClient(web, base_url=f"https://{settings.platform_root_domain}")
        page = client.get("/platform/modules")
        assert page.status_code == 200, page.status_code
        token = re.search(r'name="csrf_token" value="([^"]+)"', page.text)
        assert token is not None, "no form to send"
        ticked = set(re.findall(r'name="on" value="([a-z0-9_]+)"', page.text))
        answer = client.post(
            "/platform/modules",
            data={
                "on": sorted(ticked - off),
                "stops": module_choice.STOPS[0],
                "csrf_token": token.group(1),
            },
        )
        assert answer.status_code == 422, "the choice was not refused"
        return answer.text
    finally:
        web.dependency_overrides.clear()
        web.dependency_overrides.update(before)
