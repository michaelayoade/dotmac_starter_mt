"""Services without subscriptions: the run makes no service from one and asks
nothing of one, instead of failing.

Not run: testing is off."""

from __future__ import annotations

import uuid

from dotmac_services import jobs, ports


def test_no_service_is_made_from_a_subscription(monkeypatch) -> None:
    monkeypatch.setattr(ports, "subscribed", lambda: False)

    # nothing is read: there is no session to read with
    jobs._for_new_subscriptions(object(), uuid.uuid4())
