"""Over a category's limit, or without its receipt: refused at the start, or a
warning that needs a reason on the line."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

from dotmac_expenses import service
from dotmac_expenses.contracts import Beyond, CreateCategory, EvaluationResult


def test_refuse_is_the_start() -> None:
    command = CreateCategory(code="a", name="A")

    assert command.over_limit == command.missing_receipt == Beyond.REFUSE
    assert service._category_result(True, "refuse") == EvaluationResult.BLOCKED
    assert service._category_result(True, "warn") == EvaluationResult.WARNING
    assert service._category_result(False, "warn") == EvaluationResult.PASSED


def test_a_warning_asks_for_a_reason() -> None:
    line = SimpleNamespace(id=uuid4(), notes=None)
    claim = SimpleNamespace(lines=[line])
    found = [
        SimpleNamespace(
            result=EvaluationResult.WARNING,
            reason_code="category.line_limit",
            claim_line_id=line.id,
        )
    ]

    assert service._unexplained(claim, found)
    line.notes = "the only hotel there"
    assert not service._unexplained(claim, found)
