"""What still stands before a customer is closed (not run)."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest
from dotmac_customers import standing
from dotmac_kernel import standing as kernel


class _Source:
    right = "x.read"

    def __init__(self, label: str, level: str, items: list[Any]) -> None:
        self.label, self.level, self.items = label, level, items

    def open_in(self, db: Any, tenant_id: Any, account_id: Any) -> list[Any]:
        return self.items


def _with(monkeypatch: pytest.MonkeyPatch, *sources: _Source) -> None:
    monkeypatch.setattr(
        standing, "_sources", lambda: [(one.label, one) for one in sources]
    )
    # each source carries its level itself here
    monkeypatch.setattr(kernel, "resolve_strict", lambda db, spec, scope: spec)


ITEM = [("words", "", "")]


def test_only_a_blocking_kind_stops_the_close(monkeypatch: pytest.MonkeyPatch) -> None:
    _with(
        monkeypatch,
        _Source("Services", "block", ITEM * 2),
        _Source("Tickets", "warn", ITEM),
    )
    said = standing.why_not(None, uuid4(), uuid4())  # type: ignore[arg-type]
    assert said == "Still standing: Services (2)."


def test_a_kind_set_to_nothing_or_empty_says_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _with(
        monkeypatch,
        _Source("Services", "nothing", ITEM),
        _Source("Credit", "block", []),
    )
    assert standing.standing(None, uuid4(), uuid4()) == []  # type: ignore[arg-type]


def test_a_source_that_cannot_answer_stops_the_close(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broken = _Source("Credit", "block", [])

    def fail(*_: Any) -> list[Any]:
        raise RuntimeError("billing cannot say")

    broken.open_in = fail  # type: ignore[method-assign]
    _with(monkeypatch, broken)
    with pytest.raises(RuntimeError):
        standing.why_not(None, uuid4(), uuid4())  # type: ignore[arg-type]
