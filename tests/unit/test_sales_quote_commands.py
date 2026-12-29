"""The quote's discount and expiry are declared. New tests, unrun."""

from __future__ import annotations

from dotmac_sales.definitions import QUOTE
from dotmac_sales.manifest import module


def test_a_discount_is_a_command_with_its_own_right() -> None:
    codes = {action.code for action in QUOTE.kind.declared.spec.actions}
    assert "discount" in codes
    assert "sales.quote.discount" in {item.code for item in module.permissions}


def test_an_expired_quote_is_expired_by_a_job() -> None:
    assert "expire_quotes" in {job.code for job in module.jobs}


def test_sales_with_papers_sends_through_notices() -> None:
    from dotmac_sales.full import module as full

    assert {"template_studio", "document_rendering"} <= set(full.dependencies)
