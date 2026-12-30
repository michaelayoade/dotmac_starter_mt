"""Posts: what changes when, and that nothing needs a plan any more."""

from dotmac_content.calendar import CALENDAR
from dotmac_content.models import ContentItem


def test_a_post_changes_only_as_a_draft_and_is_planned_by_its_action() -> None:
    life = ContentItem.__kind__.lifecycle
    assert life.is_open("title", "draft")
    assert not life.is_open("title", "ready")
    steps = {step.code: step for step in life.actions}
    assert steps["plan"].sets == ("planned_for",)
    assert ContentItem.__kind__.files == ("draft",)


def test_a_post_needs_no_plan() -> None:
    assert ContentItem.__table__.c.content_plan_id.nullable
    assert ContentItem.__table__.c.campaign_id.nullable


def test_the_calendar_offers_only_the_posts_own_actions() -> None:
    codes = {step.code for step in ContentItem.__kind__.lifecycle.actions}
    assert set(CALENDAR.actions) <= codes
    assert CALENDAR.list_code == "content.post"
