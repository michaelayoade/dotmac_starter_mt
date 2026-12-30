"""Waiting for me: the mark on an action and what a module may say with it."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from dotmac_kernel.doctype import KindError, action
from dotmac_kernel.doctype_resource import _decided_elsewhere


def _model(*actions: object) -> type:
    lifecycle = type("L", (), {"actions": actions})
    kind = type("K", (), {"code": "thing", "lifecycle": lifecycle})
    return type("M", (), {"__kind__": kind})


def _step(code: str, start: tuple[str, ...], decides: bool = True) -> object:
    return action(code, code, right="thing.decide", from_states=start, decides=decides)


def test_an_action_is_no_decision_unless_it_says_so() -> None:
    assert not _step("approve", ("asked",), decides=False).decides


def test_deciding_actions_share_the_status_that_waits() -> None:
    model = _model(_step("approve", ("asked",)), _step("refuse", ("draft", "asked")))
    assert _decided_elsewhere(model, None) == {}
    with pytest.raises(KindError):
        _decided_elsewhere(
            _model(_step("approve", ("asked",)), _step("close", ("open",))), None
        )


def test_others_decide_names_only_deciding_actions() -> None:
    model = _model(_step("approve", ("asked",)), _step("start", ("a",), False))
    with pytest.raises(KindError):
        _decided_elsewhere(model, {"start": lambda *args: None})


def test_without_a_module_that_composes_the_list_nothing_is_work() -> None:
    """A source says nothing to an audience that isn't staff, or in a view that
    doesn't exist."""
    from types import SimpleNamespace

    from dotmac_kernel.waiting import work_items

    assert work_items(SimpleNamespace(audience="customer"), "mine") == ()
    assert work_items(SimpleNamespace(audience="staff"), "everything") == ()


def test_every_part_said_is_about_its_kind() -> None:
    """Columns, statuses and actions a module names for its work exist."""
    from dotmac_kernel.waiting import WORK_POINT, WorkSource
    from dotmac_projects.manifest import module as projects
    from dotmac_sales.manifest import module as sales
    from dotmac_ticketing.screens.manifest import module as ticketing
    from dotmac_work_orders.manifest import module as work_orders

    said = [
        c.entry
        for module in (projects, sales, ticketing, work_orders)
        for c in module.contributions
        if c.point == WORK_POINT
    ]
    assert len(said) == 4
    for source in said:
        assert isinstance(source, WorkSource)
        table = source.model.__table__
        kind = source.model.__kind__
        named = (source.holder, source.team, source.due, kind.title)
        for column in (*named, source.first[0]):
            assert not column or column in table.c, (source.code, column)
    for module in (projects, sales, ticketing, work_orders):
        offered = {a.code for spec in module.lists for a in spec.actions}
        for c in module.contributions:
            if c.point == WORK_POINT:
                pressed = {c.entry.take, c.entry.finish} - {""}
                assert pressed <= offered, c.entry.code


def test_my_team_is_what_every_module_says_without_myself(monkeypatch) -> None:
    from types import SimpleNamespace

    from dotmac_kernel import waiting

    me, other, third = uuid4(), uuid4(), uuid4()
    said = [
        waiting.WorkTeam("a", people=lambda ctx: [me, other]),
        waiting.WorkTeam("b", teams=lambda ctx: ["t1"], people=lambda ctx: [third]),
    ]
    monkeypatch.setattr(waiting, "active_contributions", lambda point: said)
    found = waiting.my_team(SimpleNamespace(actor_id=str(me)))
    assert found.people == {other, third} and found.teams == {"t1"}


def test_set_aside_is_ones_own_and_lapses(db, tenant_row) -> None:
    from dotmac_kernel import page_drafts

    me, other = uuid4(), uuid4()
    now = datetime.now(UTC)
    page_drafts.keep_until(db, tenant_row.id, me, "work.later:x", now + timedelta(1))
    assert page_drafts.kept(db, tenant_row.id, me, "work.later:", now) == {"x"}
    assert not page_drafts.kept(db, tenant_row.id, other, "work.later:", now)
    later = now + timedelta(2)
    assert not page_drafts.kept(db, tenant_row.id, me, "work.later:", later)
