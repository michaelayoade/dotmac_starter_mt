"""The weekly meeting report: submitted is locked, to-dos need projects."""

from __future__ import annotations

from dotmac_performance import meetings


def test_a_report_keeps_no_field_open_once_submitted():
    assert meetings.MeetingReport.__kind__.lifecycle.open == ()


def test_a_task_is_made_only_where_projects_is_on():
    steps = {a.code: a for a in meetings.MeetingTodo.__kind__.lifecycle.actions}
    assert steps["make_task"].needs
