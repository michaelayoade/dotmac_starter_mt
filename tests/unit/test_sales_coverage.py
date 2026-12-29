"""Sales' coverage question. New tests, unrun."""

from __future__ import annotations

import uuid
from typing import Any, cast

import pytest
from dotmac_kernel.contributions import Partner
from dotmac_sales import coverage


class _Network:
    def __init__(self, said: str) -> None:
        self.said = said

    def answer(
        self, db: object, tenant_id: object, place_id: object
    ) -> tuple[str, str]:
        return self.said, ""


def _answering(monkeypatch: pytest.MonkeyPatch, *said: str) -> str | None:
    answerers = tuple(
        Partner(f"net{number}", _Network(value)) for number, value in enumerate(said)
    )
    monkeypatch.setattr(coverage, "active_contributions", lambda point: answerers)
    found = coverage.ask(cast(Any, None), uuid.uuid4(), uuid.uuid4())
    return None if found is None else found.reachable


@pytest.mark.parametrize(
    "said,found",
    [
        ((), None),  # nobody answers: not asked
        (("yes",), "yes"),
        (("yes", "no"), "yes"),
        (("no", "no"), "no"),
        (("no", "unknown"), "unknown"),
        (("yes", "unknown"), "yes"),
        (("maybe",), "unknown"),
    ],
)
def test_any_yes_is_yes_and_no_needs_every_no(
    monkeypatch: pytest.MonkeyPatch, said: tuple[str, ...], found: str | None
) -> None:
    assert _answering(monkeypatch, *said) == found
