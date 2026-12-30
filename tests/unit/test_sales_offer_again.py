"""Everyday sales work declared once (not run)."""

from __future__ import annotations

from dotmac_sales.definitions import LEAD, QUOTE


def _actions(resource: object) -> dict[str, object]:
    spec = resource.kind.declared.spec  # type: ignore[attr-defined]
    return {one.code: one for one in spec.actions}


def test_a_quote_is_offered_again_with_the_quote_right() -> None:
    assert _actions(QUOTE)["revise"].permission == "sales.quote.change"  # type: ignore[attr-defined]


def test_leads_are_given_out_many_at_once() -> None:
    assert _actions(LEAD)["give"].bulk  # type: ignore[attr-defined]
