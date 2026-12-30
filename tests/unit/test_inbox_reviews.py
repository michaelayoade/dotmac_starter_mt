"""A review is an item of its own that nobody answers from here (written, not
run)."""

from __future__ import annotations

from dotmac_inbox import integrator
from dotmac_inbox.screens import conversations, reviews


def test_no_reply_is_drawn_for_a_review() -> None:
    assert not conversations._answerable({"channel": "review"})
    assert conversations._answerable({"channel": "email"})


def test_the_shape_is_the_one_the_connector_says() -> None:
    wanted = {"platform", "account", "review_id", "updated_at"}
    assert wanted <= set(reviews.REVIEW_SCHEMA["required"])
    assert integrator.reviews_contract("an_app").capability_id == "reviews.receive.v1"
