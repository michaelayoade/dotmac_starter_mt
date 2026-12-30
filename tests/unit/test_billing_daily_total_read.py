"""A daily total as another application reads it, through the router (D-1968).

Written new, not run. Stand-ins: the change list's page; no database.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

from dotmac_billing import daily_total_feed
from dotmac_kernel import resource_api, source_applications


def test_the_word_that_a_sale_is_in_it_reaches_the_reader(monkeypatch) -> None:
    content = {"number": 1, "day": "2026-03-31", "may_post_later": True}
    record = daily_total_feed.DECLARATION.serialize(
        SimpleNamespace(content=content, checksum="c")
    )
    page = {"items": [{"record": dict(record)}]}
    monkeypatch.setattr(source_applications, "_host_application", "starter")
    monkeypatch.setattr(
        resource_api, "_FEED_MARK", [lambda db, principal: ("mark-of-here", False)]
    )
    monkeypatch.setattr(
        resource_api,
        "changes_page",
        lambda *a, **k: SimpleNamespace(as_dict=lambda: page),
    )
    # published again: it binds what is patched above
    router = resource_api.publish_router(
        daily_total_feed.DECLARATION, fields=daily_total_feed._FIELDS
    )
    path = resource_api.feed_path(daily_total_feed.RESOURCE)
    (route,) = (one for one in router.routes if one.path == path)
    answer = route.endpoint(db=None, principal=None)
    (item,) = json.loads(answer.body)["items"]
    assert item["record"] == record and item["record"]["may_post_later"] is True
