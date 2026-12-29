"""A number declared on a table that exists keeps its rule."""

from dotmac_kernel.record_numbers import number_columns
from dotmac_subscriptions.models import SubscriptionContract


def test_the_service_number_is_given_from_its_series() -> None:
    import dotmac_subscriptions.definitions  # noqa: F401  (declares the kinds)

    columns = number_columns(SubscriptionContract.__table__)
    assert [(c.name, rule.series) for c, rule in columns] == [
        ("service_number", "service")
    ]
