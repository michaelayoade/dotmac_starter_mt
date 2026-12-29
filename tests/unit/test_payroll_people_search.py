"""A person past the first ones drawn is still found and accepted. Not run."""

from __future__ import annotations

from uuid import uuid4

from dotmac_payroll import loan_form


def test_a_value_that_is_no_id_names_nobody() -> None:
    assert loan_form._people.named(None, ["not-an-id"]) == []


def test_more_says_when_the_drawn_ones_are_not_all(monkeypatch) -> None:
    held = [(str(uuid4()), f"P{n}") for n in range(51)]
    monkeypatch.setattr(
        loan_form._People, "_rows", lambda self, ctx, limit=50: held[:limit]
    )
    assert loan_form._people.more(None)
    assert len(loan_form._people(None)) == 50
