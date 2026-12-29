"""A sold plan takes the price on sale today, never one planned for later."""

from types import SimpleNamespace
from uuid import UUID

from dotmac_subscriptions import sold


def test_only_a_version_on_sale_today_is_read() -> None:
    asked: list = []
    db = SimpleNamespace(scalar=lambda query: asked.append(str(query)))
    assert sold._published_price(db, UUID(int=1), UUID(int=2), "NGN") is None
    assert "effective_from <=" in asked[0]
    assert "effective_until IS NULL" in asked[0]
    assert "effective_until >" in asked[0]
