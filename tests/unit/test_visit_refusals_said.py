"""A visit's refusal is said to the person who pressed (D-1356): the state is a
conflict, what was given is a bad request, and no sentence is a fault."""

from __future__ import annotations

import ast
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from dotmac_kernel.exceptions import BadRequestError, ConflictError
from dotmac_work_orders.field import give_back, refused_to_sign, sign_off
from dotmac_work_orders.wiring import _when

MODULE = Path(__file__).resolve().parents[2] / "packages/dotmac-work-orders/src"
NOW = datetime(2026, 12, 27, tzinfo=UTC)


def _act(**values: object) -> SimpleNamespace:
    return SimpleNamespace(values=values, reason="")


def test_no_visit_sentence_is_raised_as_a_fault() -> None:
    bare = [
        f"{path.name}:{node.lineno}"
        for path in sorted(MODULE.rglob("*.py"))
        for node in ast.walk(ast.parse(path.read_text()))
        if isinstance(node, ast.Raise)
        and isinstance(node.exc, ast.Call)
        and getattr(node.exc.func, "id", "") == "DomainError"
    ]
    assert bare == []


def test_started_work_is_not_given_back() -> None:
    with pytest.raises(ConflictError, match="give the visit to a colleague"):
        give_back(SimpleNamespace(status="in_progress"))


def test_a_signed_visit_is_not_refused_again() -> None:
    with pytest.raises(ConflictError, match="signed already"):
        refused_to_sign(SimpleNamespace(signoff="signed", signoff_by=None), _act(), NOW)


def test_a_signature_without_a_name_is_asked_for() -> None:
    row = SimpleNamespace(signoff=None, signoff_by=None)
    with pytest.raises(BadRequestError, match="Take their name"):
        sign_off(row, _act(), NOW)


def test_a_plan_without_a_time_asks_for_one() -> None:
    with pytest.raises(BadRequestError, match="day and time"):
        _when(_act(scheduled_start=None))
