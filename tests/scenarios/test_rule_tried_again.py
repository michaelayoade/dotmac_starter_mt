"""A supervisor writes a rule on the Automations page: a new ticket is given a
category. They try it, publish it, switch it off and on. The category it names
isn't kept yet, so the run fails; they add the category and press Try again on
the runs page, and the job does the step once.

Every press is a page's. Stand-in: the mailed invitation link
(`staff_browser.py`). Written new, not run.
"""

from __future__ import annotations

import html
import re
from collections.abc import Iterator
from uuid import UUID

import pytest
from dotmac_kernel.branding import reset_brand_cache
from dotmac_kernel.testing.kind_conformance import World
from dotmac_workflow_runtime.automation_models import AutomationRun
from sqlalchemy import select

from tests.scenarios.browser import Browser, browsers, not_offered, said
from tests.scenarios.journey import Held, kind, later, make
from tests.scenarios.people import Cast
from tests.scenarios.staff_browser import signs_in

LEAD = ("supervisor", "supervisor")
RULES = "/admin/automations"


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.fixture
def own_address(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("BRAND_APP_URL", "https://walk.example.org")
    reset_brand_cache()
    yield
    reset_brand_cache()


def _ticket(cast: Cast, held: Held, name: str) -> str:
    with cast.acting(*LEAD) as ctx:
        make(
            ctx,
            held,
            f"walk:{held.run}:{name}",
            name,
            "ticket",
            given={"title": f"Made-up fault {name} {held.run[:8]}", "customer": ""},
        )
    return held.ids[name]


def _category_of(cast: Cast, ticket: str) -> str:
    with cast.acting(*LEAD) as ctx:
        model = kind("ticket").model
        row = ctx.db.get(model, UUID(ticket), populate_existing=True)
        return str(row.category_id or "")


def _second_tries(cast: Cast, ticket: str) -> int:
    with cast.acting(*LEAD) as ctx:
        return len(
            ctx.db.scalars(
                select(AutomationRun.id).where(
                    AutomationRun.tenant_id == ctx.tenant_id,
                    AutomationRun.record_id == UUID(ticket),
                    AutomationRun.asked_by.is_not(None),
                )
            ).all()
        )


def _job(cast: Cast) -> None:
    cast.run_job("workflow_runtime", "automation_run_due")


def _press(office: Browser, rule: str, button: str, **fields: str) -> None:
    """One button of the rule's own page."""
    page = office.open(rule)
    done = office.send(page, f"{rule}/{button}", **fields)
    assert done.status_code == 303, (button, done.status_code, done.text[:500])


@pytest.mark.journey("J76")
def test_a_failed_run_is_tried_again(cast: Cast, own_address: None) -> None:
    held = Held()
    code = f"walk-{held.run[:8]}"
    name = f"Sort new tickets {held.run[:8]}"
    # scripts are left out by decision: what they did is a rule, a schedule,
    # an action or a report
    later(
        "scripts",
        "no script is written or run: none are kept",
        decided="2026-12-27",
        paper="COORDINATION.md",
    )
    with browsers(cast) as another:
        office = another()
        signs_in(cast, held, office, "supervisor screen", "supervisor")
        written = {
            "record_kind": "ticket",
            "name": name,
            "event": "made",
            "effect": "ticketing.category",
            "ticketing.category:category": code,
        }
        new = office.open(f"{RULES}/new?record_kind=ticket")
        tried = office.send(new, f"{RULES}/new", **written, trial="1")
        assert tried.status_code == 200
        assert said(tried, "records match now"), "no trial was shown"
        saved = office.send(new, f"{RULES}/new", **written)
        assert saved.status_code == 303, "the rule was not saved"
        rule = saved.headers["location"]
        draft = office.open(rule)
        version = re.search(r'name="version" value="(\d+)"', draft.text)
        assert version, "the page offers nothing to publish"
        _press(office, rule, "publish", version=version.group(1))

        # off: a new ticket has no run
        _press(office, rule, "switch", on="")
        quiet = _ticket(cast, held, "quiet")
        _job(cast)
        assert not _category_of(cast, quiet)
        assert said(office.open(f"{rule}/runs"), "No runs")
        _press(office, rule, "switch", on="1")

        # on: the step fails, for there is no such category, and did nothing
        ticket = _ticket(cast, held, "first")
        _job(cast)
        runs = office.open(f"{rule}/runs")
        assert said(runs, "failed") and said(runs, "unknown category")
        assert not _category_of(cast, ticket)
        link = re.search(r"\?again=([0-9a-f-]{36})", runs.text)
        assert link, "the failed run is not offered again"

        with cast.acting(*LEAD) as ctx:
            make(
                ctx,
                held,
                f"walk:{held.run}:category",
                "category",
                "ticket_category",
                given={"code": code, "name": "Made-up line fault"},
            )
        run = UUID(link.group(1))
        asked = office.open(f"{rule}/runs?again={run}")
        assert said(asked, "Will be done:"), "nothing says what a second try does"
        action = f"{rule}/runs/{run}/again"
        assert f'{action}"' in html.unescape(asked.text)
        again = office.send(asked, action)
        assert again.status_code == 303, "the second try was not asked for"
        _job(cast)

        assert _category_of(cast, ticket) == held.ids["category"]
        assert not _category_of(cast, quiet), "a run was made while it was off"
        after = office.open(f"{rule}/runs")
        assert said(after, "Category set.")
        # the failed one stays as it was, beside the one that did the step
        assert said(after, "unknown category") and said(after, "Tried again")
        assert f"?again={run}" not in after.text
        once = office.open(f"{rule}/runs?again={run}")
        assert said(once, "It was already tried again.")
        not_offered(once, action, there="It was already tried again.")

        # sent all the same, from the page drawn before: the server refuses it
        twice = office.send(asked, action)
        assert twice.status_code == 400, "a second try was taken twice"
        assert said(twice, "It was already tried again.")
        _job(cast)
        assert _second_tries(cast, ticket) == 1
