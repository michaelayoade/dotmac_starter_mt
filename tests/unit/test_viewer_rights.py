"""The start check for a right asked through the viewer and never looked up."""

from __future__ import annotations

import sys
from types import SimpleNamespace
from typing import Any

import pytest
from dotmac_kernel import contributions, viewer_rights
from dotmac_kernel.page_lookups import record_choices

_NAMED = "shop.order.named"
_ASKED = "shop.order.change"


def _helper(ctx: Any, right: str) -> bool:
    return ctx.can(right)


def _press(ctx: Any) -> None:
    ctx.can(_ASKED)


def _through_a_helper(ctx: Any) -> None:
    _helper(ctx, _ASKED)


def _from_a_row(ctx: Any, rows: list[Any]) -> list[Any]:
    return [row for row in rows if ctx.can(row.right)]


def _handed_on(ctx: Any) -> None:
    port = ctx.db.port()
    port.open(ctx)


def _item(asked: tuple[str, ...] = ()) -> Any:
    action = SimpleNamespace(permission=_NAMED)
    spec = SimpleNamespace(
        read=_NAMED, actions=(action,), version=None, reader=SimpleNamespace()
    )
    return SimpleNamespace(
        code="shop.order",
        model=SimpleNamespace(
            __kind__=SimpleNamespace(code="order", record_actions=())
        ),
        kind=SimpleNamespace(declared=SimpleNamespace(spec=spec)),
        data=SimpleNamespace(columns=()),
        record=None,
        asks_rights=lambda: asked,
    )


@pytest.fixture
def read(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Read this module's functions as a module's, with these rights declared."""
    known = SimpleNamespace(codes=lambda: (_NAMED, _ASKED))
    monkeypatch.setattr(viewer_rights, "active_permissions", lambda: known)
    monkeypatch.setattr(viewer_rights, "_read", lambda module: module == __name__)

    def of(function: Any, *asked: str) -> tuple[list[str], list[str]]:
        monkeypatch.setattr(viewer_rights, "_roots", lambda item: [function])
        monkeypatch.setattr(
            "dotmac_kernel.doctype_resource.loaded_resources", lambda: ()
        )
        return viewer_rights.findings([_item(asked)])

    return of


@pytest.mark.parametrize("function", [_press, _through_a_helper])
def test_a_right_never_looked_up_is_named(read: Any, function: Any) -> None:
    unnamed, _ = read(function)
    assert len(unnamed) == 1
    assert unnamed[0].startswith(f"shop.order: {_ASKED} is asked in")


def test_a_named_right_is_not_reported(read: Any) -> None:
    assert read(_press, _ASKED) == ([], [])


@pytest.mark.parametrize(
    ("function", "said"), [(_from_a_row, "row.right"), (_handed_on, "port.open")]
)
def test_what_cannot_be_read_is_named(read: Any, function: Any, said: str) -> None:
    unnamed, unread = read(function)
    assert unnamed == []
    assert len(unread) == 1 and said in unread[0]


def test_a_right_of_an_absent_module_is_not_asked_of_the_platform(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    known = SimpleNamespace(codes=lambda: (_NAMED,))
    monkeypatch.setattr(viewer_rights, "active_permissions", lambda: known)
    assert viewer_rights.rights_where_installed(_NAMED, _ASKED)() == (_NAMED,)


def _imports_locally(ctx: Any) -> None:
    from wave import open as opened  # a module nothing else here loads

    opened(ctx)


def test_a_start_imports_nothing(read: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delitem(sys.modules, "wave", raising=False)
    read(_imports_locally)
    assert "wave" not in sys.modules


def _searches(ctx: Any) -> None:
    record_choices(ctx, "shop.people")


def test_a_right_of_another_datas_rule_is_named(
    read: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    def rule(code: str, box_of: str = "") -> tuple[set[str], set[str]]:
        return {_ASKED}, set()  # what that data asks

    monkeypatch.setattr(viewer_rights, "_data_rule", rule)
    unnamed, _ = read(_searches)
    assert unnamed == [
        f"shop.order: {_ASKED} is asked in the rule of data shop.people, read in "
        f"{__name__}._searches and never looked up"
    ]


def test_partys_own_rule_is_read_from_its_real_data(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dotmac_kernel import contributions
    from dotmac_party.lists import WAYS_DATA

    monkeypatch.setattr(contributions, "installed_datasets", lambda: (WAYS_DATA,))
    found = viewer_rights._data_rule(WAYS_DATA.code)
    assert found is not None
    wanted, unread = found
    assert {"party.see_all", WAYS_DATA.permission} <= wanted
    assert any("opener.read_right" in one for one in unread)


def test_the_real_outage_givers_ask_the_ticket_and_visit_rights(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dotmac_kernel import contributions
    from dotmac_network_assurance import definitions, ticket_link, visit_link

    point = "network_assurance.follow_up"
    given = tuple(
        one.entry
        for module in (ticket_link.module, visit_link.module)
        for one in module.contributions
    )
    monkeypatch.setattr(contributions, "installed_points", lambda: {point: given})
    assert viewer_rights._points_named([definitions._choices]) == {point}
    rights = {
        right for asked, _, _ in viewer_rights._given({point}, set()) for right in asked
    }
    assert {"ticketing.work", "work_orders.visit.change"} <= rights


def _given_on(can: Any) -> bool:
    return can(_ASKED)


def _hands_the_question(ctx: Any) -> None:
    _given_on(can=ctx.can)


def _takes_the_question(ctx: Any) -> None:
    holds = ctx.can
    holds(_ASKED)


def _hands_on_with_a_fallback(ctx: Any) -> None:
    _takes_or_keeps(ctx.can)


def _takes_or_keeps(can: Any) -> None:
    can = can or str
    _given_on(can or str)


@pytest.mark.parametrize(
    "function",
    [_hands_the_question, _takes_the_question, _hands_on_with_a_fallback],
)
def test_a_question_handed_on_is_followed(read: Any, function: Any) -> None:
    unnamed, unread = read(function)
    assert unread == []
    assert len(unnamed) == 1
    assert unnamed[0].startswith(f"shop.order: {_ASKED} is asked in")


def _from_data(can: Any, rows: list[Any]) -> list[Any]:
    return [row for row in rows if can(row.right)]


def _asks_of_data(ctx: Any) -> None:
    _from_data(ctx.can, [])


def test_a_right_from_data_is_what_the_module_names(
    read: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    said = lambda: {_ASKED}  # noqa: E731 - what `asks_of_can` answers
    monkeypatch.setitem(globals(), "asks_of_can", said)
    unnamed, unread = read(_asks_of_data)
    assert unread == []
    assert len(unnamed) == 1 and _ASKED in unnamed[0]


def test_a_list_no_resource_covers_is_judged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    known = SimpleNamespace(codes=lambda: (_NAMED, _ASKED))
    monkeypatch.setattr(viewer_rights, "active_permissions", lambda: known)
    monkeypatch.setattr(viewer_rights, "_read", lambda module: module == __name__)
    monkeypatch.setattr("dotmac_kernel.doctype_resource.loaded_resources", lambda: ())
    spec = SimpleNamespace(
        code="shop.hand",
        read=_NAMED,
        actions=(),
        filters=(),
        export_permission=None,
        version=None,
        columns="shop.hand",
        reader=_press,
    )
    manifest = SimpleNamespace(lists=(spec,), column_catalogues=(), record_buttons=())
    monkeypatch.setattr(
        "dotmac_kernel.contributions.installed_manifests", lambda: (manifest,)
    )
    unnamed, _ = viewer_rights.findings()
    assert [line.split(" is asked")[0] for line in unnamed] == [f"shop.hand: {_ASKED}"]


def test_a_box_naming_nothing_is_said(monkeypatch: pytest.MonkeyPatch) -> None:
    from dotmac_kernel.list_of import _RecordChoices

    box = SimpleNamespace(name="who", options=_RecordChoices("nobody_at_all", ""))
    action = SimpleNamespace(code="pick", permission=_NAMED, fields=(box,))
    spec = SimpleNamespace(actions=(action,))
    monkeypatch.setattr("dotmac_kernel.contributions.installed_datasets", lambda: ())
    found = viewer_rights._Found(set())
    viewer_rights._boxes_of_nothing("shop.hand", spec, found)
    assert found.nowhere == {
        "shop.hand: box pick.who names nobody_at_all, which is no data: never offered"
    }


def test_a_short_name_reads_its_kinds_data(monkeypatch: pytest.MonkeyPatch) -> None:
    from dotmac_kernel.record_kind import _Links

    kind = SimpleNamespace(code="warehouse")
    monkeypatch.setattr("dotmac_kernel.doctype.kind_named", lambda code: (kind, None))
    monkeypatch.setattr(
        "dotmac_kernel.doctype_resource._data_code", lambda said: "shop.warehouse"
    )
    monkeypatch.setattr(
        "dotmac_kernel.contributions.installed_datasets",
        lambda: (SimpleNamespace(code="shop.warehouse"),),
    )
    assert _Links("warehouse").code == "shop.warehouse"
    assert _Links("shop.other").code == "shop.other"


def test_the_staff_page_looks_up_every_openers_rights_with_party_composed() -> None:
    from dotmac_kernel.contributions import (
        ContributionRegistry,
        install_contributions,
    )
    from dotmac_party import openers
    from dotmac_party.manifest import module as party
    from dotmac_people.manifest import _staff_rights
    from dotmac_people.manifest import module as people
    from dotmac_people.party_people import module as link

    names = ("_active", "_datasets", "_grounds", "_followers", "_links")
    held = {name: getattr(contributions, name) for name in (*names, "_manifests")}
    install_contributions(ContributionRegistry([party, people, link]))
    try:
        assert openers.opening_rights() <= _staff_rights()
    finally:
        for name, value in held.items():
            setattr(contributions, name, value)
