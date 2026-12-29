"""Customers chosen in the list go to a campaign, and nothing else sends."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from uuid import uuid4

from dotmac_campaigns import customers_link
from dotmac_customers.manifest import module


def test_message_is_offered_only_where_campaigns_is_composed() -> None:
    offered = [a for spec in module.lists for a in spec.actions if a.code == "message"]
    assert len(offered) == 3
    assert {a.needs_module for a in offered} == {"campaigns"}
    assert "campaigns" not in module.dependencies
    sections = [s for r in module.records for s in r.sections if s.key == "campaigns"]
    assert [s.needs_module for s in sections] == ["campaigns"]
    assert customers_link.module.joins == ("campaigns", "customers")


def test_without_the_right_to_see_customers_nobody_is_handed_over() -> None:
    ctx: Any = SimpleNamespace(can=lambda code: False)
    assert customers_link.people(ctx, [uuid4()]) == []
    assert customers_link.visible(ctx, [uuid4()]) == []
