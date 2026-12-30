"""A service's kind of connection can be said after the sale, and a company may
add its own fields to services."""

from __future__ import annotations

import dotmac_subscriptions.definitions  # noqa: F401
from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import field_of
from dotmac_kernel.record_own_fields import takes_own_fields
from dotmac_subscriptions.models import SubscriptionContract


def test_the_kind_of_connection_can_be_changed() -> None:
    said = field_of(SubscriptionContract.__table__.c.connection_kind)
    assert said is not None and said.uses & Use.CHANGE


def test_services_take_the_companys_own_fields() -> None:
    assert takes_own_fields(SubscriptionContract)
