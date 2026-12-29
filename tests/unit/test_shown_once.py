"""A value shown once is in no representation that a log would keep."""

from __future__ import annotations

from dotmac_kernel.record_actions import ShownOnce, give, taking


def test_the_value_is_handed_over_and_not_printed() -> None:
    with taking() as held:
        give("new_key", lambda: ShownOnce("Key", "made-up-value"))
    assert held[0].value == "made-up-value"
    assert "made-up-value" not in repr(held[0])
