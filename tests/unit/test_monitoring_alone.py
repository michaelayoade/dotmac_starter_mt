"""Monitoring stands alone: telling people is a link."""

from __future__ import annotations

from dotmac_network_observability.manifest import module
from dotmac_network_observability.telling import module as telling


def test_monitoring_asks_for_no_other_module():
    assert module.dependencies == ()
    assert "tell_alarms" not in [job.code for job in module.jobs]


def test_people_are_told_only_with_templates_and_escalations():
    assert set(telling.joins) == {
        "network_observability",
        "template_studio",
        "operational_escalations",
    }
    assert [job.code for job in telling.jobs] == ["tell_alarms"]
