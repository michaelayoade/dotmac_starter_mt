"""The home's figures: visibility, isolation, absence (pure, no database)."""

from __future__ import annotations

import pytest
from dotmac_kernel.lists import FigureSpec, ListRegistry, ListSpec
from dotmac_kernel.web_surfaces import LocalizedText
from dotmac_staff_workspace.home_figures import (
    FigureValue,
    build_levels,
    visible_figures,
)


class _Reader:
    def page(self, *a):
        return []

    count = records = ids = rows = page


def _text(key: str) -> LocalizedText:
    return LocalizedText(f"t.{key.lower()}", key)


def _registry(*figures: FigureSpec, read: str = "things.read") -> ListRegistry:
    spec = ListSpec(
        code="things",
        title=_text("Things"),
        route="list",
        read=read,
        columns="things",
        reader=_Reader(),
    )
    return ListRegistry([("m", spec)], [("m", f) for f in figures])


def _fig(key: str, level: str = "attention", **kw) -> FigureSpec:
    return FigureSpec(
        key=key,
        label=_text(key),
        list_code=kw.pop("list_code", "things"),
        permission=kw.pop("permission", "things.read"),
        level=level,
        **kw,
    )


def _run(registry, holds=lambda c: True, read=None, **kw):
    return build_levels(
        registry,
        holds,
        read=read or (lambda f: FigureValue("3")),
        label=lambda t: t.default,
        address=lambda f: f"/lists/{f.list_code}?k={f.key}",
        retry=lambda f: f"/home?retry={f.key}",
        **kw,
    )


def test_no_figures_at_all_is_an_empty_result_not_an_error() -> None:
    assert _run(ListRegistry()) == ()
    assert _run(_registry()) == ()


def test_a_figure_needs_both_its_own_and_its_lists_permission() -> None:
    reg = _registry(_fig("a", permission="x.read"))
    assert _run(reg, holds=lambda c: c == "x.read") == ()
    assert _run(reg, holds=lambda c: c == "things.read") == ()
    assert len(_run(reg, holds=lambda c: True)) == 1


def test_a_figure_naming_no_known_list_is_dropped() -> None:
    assert _run(_registry(_fig("a", list_code="ghost"))) == ()


def test_a_failing_figure_is_unavailable_with_retry_and_the_rest_still_show() -> None:
    reg = _registry(_fig("bad"), _fig("good", position=1))

    def read(f):
        if f.key == "bad":
            raise TimeoutError("slow")
        return FigureValue("7")

    (level,) = _run(reg, read=read)
    states = {f.label: f for f in level.figures}
    assert states["bad"].state == "unavailable" and states["bad"].value == ""
    assert states["bad"].retry_href == "/home?retry=bad"
    assert states["good"].value == "7" and states["good"].href.endswith("k=good")


def test_a_zero_is_shown_as_zero_not_hidden() -> None:
    (level,) = _run(_registry(_fig("z")), read=lambda f: FigureValue("0"))
    assert level.figures[0].value == "0" and level.figures[0].state == "live"


def test_the_link_is_the_lists_address() -> None:
    (level,) = _run(_registry(_fig("a")))
    assert level.figures[0].href == "/lists/things?k=a"


def test_figures_group_by_level_in_order_and_empty_levels_are_absent() -> None:
    reg = _registry(_fig("p", "performance"), _fig("a", "attention"))
    assert [lv.key for lv in _run(reg)] == ["attention", "performance"]
    assert [lv.key for lv in _run(reg, only_level="performance")] == ["performance"]


def test_hidden_and_off_by_default_follow_the_tenants_choice() -> None:
    reg = _registry(_fig("a"), _fig("b", on_by_default=False))
    assert [f.key for f in visible_figures(reg, lambda c: True)] == ["a"]
    assert [f.key for f in visible_figures(reg, lambda c: True, enabled=["b"])] == [
        "a",
        "b",
    ]
    assert [
        f.key for f in visible_figures(reg, lambda c: True, hidden=["a"], enabled=["a"])
    ] == []


def test_an_amount_figure_carries_period_and_comparison() -> None:
    reg = _registry(
        _fig(
            "amt",
            "performance",
            kind="amount",
            amount_column="total",
            period="p",
            comparison="c",
        )
    )
    (level,) = _run(
        reg, read=lambda f: FigureValue("NGN 5", "This month", "Against last month")
    )
    fig = level.figures[0]
    assert fig.state == "period" and fig.period == "This month"


def test_the_order_is_position_then_key() -> None:
    reg = _registry(_fig("b", position=1), _fig("a", position=1), _fig("c"))
    assert [f.key for f in visible_figures(reg, lambda c: True)] == ["c", "a", "b"]


def test_an_unknown_level_in_the_registry_is_refused_not_silently_dropped() -> None:
    with pytest.raises(ValueError):
        _run(_registry(_fig("a", "nowhere")))
