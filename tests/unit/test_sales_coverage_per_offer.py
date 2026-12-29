"""What is sold says whether its order needs a yes from coverage; the company's
setting is the rule only where it says nothing."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from dotmac_sales import coverage, handover, paid


def _line(ref: str, position: int, *, for_line: int | None = None, status="open"):
    return SimpleNamespace(
        catalogue_ref=ref,
        line_kind="recurring",
        position=position,
        for_line=for_line,
        status=status,
    )


def _order(*lines: Any) -> Any:
    return SimpleNamespace(
        tenant_id=uuid4(), lines=list(lines), quote=SimpleNamespace(lead_id=None)
    )


@pytest.fixture(autouse=True)
def _offers(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stand-in for the owner of the plans: "yes", "no", anything else nothing."""
    said = {"yes": True, "no": False}
    target = SimpleNamespace(coverage_check=lambda db, t, kind, ref: said.get(ref))
    monkeypatch.setattr(
        handover,
        "active_contributions",
        lambda point: [SimpleNamespace(target=target)],
    )


def _held(monkeypatch: pytest.MonkeyPatch, setting: bool, order: Any) -> bool:
    monkeypatch.setattr(paid, "resolve", lambda *a, **k: setting)
    # no place: the answer is not known
    return paid.coverage_unknown(SimpleNamespace(), order)


@pytest.mark.parametrize("setting", [False, True])
def test_a_plan_that_needs_a_check_is_held_whatever_the_company_says(
    monkeypatch: pytest.MonkeyPatch, setting: bool
) -> None:
    order = _order(_line("yes", 1), _line("no", 2), _line("item", 3))
    assert _held(monkeypatch, setting, order) is True


def test_only_plans_that_need_none_go_on_though_the_company_holds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    order = _order(_line("no", 1), _line("item", 2, for_line=1))
    assert _held(monkeypatch, True, order) is False


@pytest.mark.parametrize("setting", [False, True])
def test_where_one_line_says_nothing_the_company_decides(
    monkeypatch: pytest.MonkeyPatch, setting: bool
) -> None:
    order = _order(_line("no", 1), _line("item", 2))
    assert _held(monkeypatch, setting, order) is setting


def test_a_cancelled_line_says_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    order = _order(_line("yes", 1, status="cancelled"), _line("item", 2))
    assert _held(monkeypatch, False, order) is False


def test_a_clear_yes_lets_a_needed_one_go_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(paid, "_answer", lambda *a: coverage.YES)
    assert _held(monkeypatch, False, _order(_line("yes", 1))) is False
