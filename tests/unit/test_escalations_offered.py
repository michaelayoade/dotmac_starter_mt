"""What is raised from an event is offered on the Escalations page: without
a row there no policy can be made and nobody is ever told."""

from __future__ import annotations

from dotmac_inbox import escalation_link
from dotmac_network_observability import telling
from dotmac_operational_escalations.definitions import declared
from dotmac_support_flows.contracts import FlowConfig
from dotmac_support_flows.standard import offer_escalations


def test_an_unanswered_conversation_is_offered() -> None:
    escalation_link.install()
    assert (escalation_link.SUBJECT, escalation_link.TRIGGER) in declared()


def test_an_unanswered_alarm_is_offered() -> None:
    assert (telling.SUBJECT, telling.TRIGGER) in declared()


def test_a_late_and_an_at_risk_ticket_are_offered() -> None:
    cfg = FlowConfig()
    offer_escalations(cfg)
    for trigger in (cfg.late_trigger, cfg.at_risk_trigger, cfg.created_trigger):
        assert (cfg.subject_type, trigger) in declared()
