"""U4: figures and sections, drawing only."""

from __future__ import annotations

import dotmac_ui
import pytest
from dotmac_ui.figures import FigureView, SectionView, visible_sections
from jinja2 import Environment, FileSystemLoader, StrictUndefined

ENV = Environment(
    loader=FileSystemLoader(str(dotmac_ui.template_dir())),
    autoescape=True,
    undefined=StrictUndefined,
)
MOD = ENV.get_template("dotmac_ui/components/figures.html").module


def test_a_live_count_says_now_and_has_no_comparison() -> None:
    html = str(MOD.figure_card(FigureView("Open", "7", href="/t?s=open")))
    assert ">7<" in html and ">Now<" not in html
    assert 'href="/t?s=open"' in html and "dmui-figure--live" in html
    assert "comparison" not in html


def test_a_period_figure_needs_period_and_comparison() -> None:
    with pytest.raises(ValueError):
        FigureView("Sales", "9", state="period", period="This month")
    html = str(
        MOD.figure_card(
            FigureView(
                "Sales", "9", "period", period="This month", comparison="vs last"
            )
        )
    )
    assert "This month" in html and "vs last" in html


def test_an_unreadable_figure_is_unavailable_with_retry_never_zero() -> None:
    html = str(
        MOD.figure_card(FigureView("Open", state="unavailable", retry_href="/r"))
    )
    assert ">Unavailable<" in html and 'href="/r"' in html and ">Retry<" in html
    assert ">0<" not in html and "dmui-figure__value" not in html
    with pytest.raises(ValueError):
        FigureView("Open", "")  # an available figure needs a value, never blank


def test_a_section_with_no_figures_draws_nothing_and_a_page_with_none_is_finished() -> (
    None
):
    assert str(MOD.figure_section(SectionView("Empty"))).strip() == ""
    page = str(MOD.figure_home([SectionView("Empty")]))
    assert "dmui-empty-state" in page and "Nothing to show yet" in page
    custom = str(MOD.figure_home([], words={"figure.empty_title": "Quiet"}))
    assert "Quiet" in custom


def test_the_home_draws_one_section_per_workspace_that_has_figures() -> None:
    sections = [
        SectionView("People", "/p", (FigureView("Active", "3"),)),
        SectionView("Work", "/w"),
        SectionView("Money", "/m", (FigureView("Due", state="unavailable"),)),
    ]
    html = str(MOD.figure_home(sections))
    assert html.count('<section class="dmui-section-card"') == 2 and "Work" not in html
    assert 'href="/p"' in html


def test_visible_sections_cut_each_section_to_the_setting() -> None:
    figures = tuple(FigureView(f"F{i}", str(i)) for i in range(6))
    cut = visible_sections([SectionView("A", "", figures), SectionView("B")], 4)
    assert [len(s.figures) for s in cut] == [4]


# --------------------------------------------------- levels (central home)
from dotmac_ui.figures import (  # noqa: E402
    DEFAULT_LEVELS,
    LevelDeclaration,
    resolve_levels,
)


def _fig(label, level, value="1"):
    return FigureView(label, value, level=level)


def test_levels_default_to_attention_work_performance_in_order() -> None:
    levels = resolve_levels(
        [_fig("c", "performance"), _fig("a", "attention"), _fig("b", "work")]
    )
    assert [lv.key for lv in levels] == ["attention", "work", "performance"]
    assert [lv.style for lv in levels] == ["strong", "normal", "compact"]
    assert [d.key for d in DEFAULT_LEVELS] == ["attention", "work", "performance"]


def test_a_tenant_renames_reorders_and_hides_levels() -> None:
    figs = [_fig("a", "attention"), _fig("b", "work"), _fig("c", "performance")]
    levels = resolve_levels(
        figs,
        overrides={
            "work": {"hidden": True},
            "attention": {"label": "Look now"},
            "performance": {"order": 5},
        },
    )
    assert [(lv.key, lv.label) for lv in levels] == [
        ("performance", "Performance"),
        ("attention", "Look now"),
    ]
    assert [lv.key for lv in resolve_levels([_fig("a", "work")])] == ["work"]


def test_an_app_may_declare_other_levels_and_an_unknown_level_is_refused() -> None:
    declared = (*DEFAULT_LEVELS, LevelDeclaration("billing", "Billing", 15, "normal"))
    levels = resolve_levels([_fig("x", "billing"), _fig("y", "attention")], declared)
    assert [lv.key for lv in levels] == ["attention", "billing"]
    with pytest.raises(ValueError):
        resolve_levels([_fig("x", "nowhere")])
    with pytest.raises(ValueError):
        LevelDeclaration("k", "L", 1, "loud")


def test_levels_draw_in_given_order_with_zero_calm_and_unavailable() -> None:
    import dotmac_ui
    from jinja2 import Environment, FileSystemLoader, StrictUndefined

    env = Environment(
        loader=FileSystemLoader(str(dotmac_ui.template_dir())),
        autoescape=True,
        undefined=StrictUndefined,
    )
    macro = env.get_template("dotmac_ui/components/figures.html").module.figure_levels
    levels = resolve_levels(
        [
            _fig("Zero", "attention", "0"),
            FigureView("Gone", state="unavailable", retry_href="/x", level="attention"),
            _fig("Mine", "work", "4"),
        ]
    )
    html = str(macro(levels))
    assert html.index("Needs attention") < html.index("My work")
    assert "dmui-figure--zero" in html and "Unavailable" in html and "Retry" in html
    assert "dmui-level--strong" in html
    assert "Performance" not in html  # no figures: the level is not drawn
    assert "dmui-empty-state" in str(macro(()))
