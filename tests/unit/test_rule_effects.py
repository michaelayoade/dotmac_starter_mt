"""What a rule may do to tickets and conversations."""

from __future__ import annotations

from uuid import uuid4

import dotmac_inbox.screens.effects as inbox_effects
import dotmac_ticketing.screens.effects as ticket_effects
import pytest
from dotmac_kernel.automation_port import About, effects
from dotmac_kernel.exceptions import BadRequestError


def _about(kind: str) -> About:
    return About(kind, uuid4(), "title", uuid4(), "rule")


def test_offered_effects_name_no_status_service_or_money() -> None:
    ticket_effects.offer()
    inbox_effects.offer()
    ours = {c for c in effects() if c.startswith(("ticketing.", "inbox."))}
    assert ours == {
        "ticketing.assign",
        "ticketing.close",
        "ticketing.priority",
        "ticketing.category",
        "ticketing.reply",
        "ticketing.team",
        "inbox.to_team",
        "inbox.assign",
        "inbox.tag",
    }


@pytest.mark.parametrize(
    "run", [ticket_effects.priority, ticket_effects.category, ticket_effects.reply]
)
def test_a_ticket_effect_refuses_another_kind(run) -> None:  # noqa: ANN001
    with pytest.raises(BadRequestError):
        run(None, _about("conversation"), {}, "key")


def test_a_conversation_effect_refuses_another_kind() -> None:
    with pytest.raises(BadRequestError):
        inbox_effects.tag(None, _about("ticket"), {"tag": "x"}, "key")


def test_a_rule_closes_by_the_tickets_own_action(monkeypatch) -> None:
    pressed: list = []
    monkeypatch.setattr(ticket_effects, "_ticket", lambda ctx, about: (None, 1))
    monkeypatch.setattr(
        ticket_effects,
        "carry_out",
        lambda ctx, model, code, record_id, **said: pressed.append(
            (code, record_id, said["reason"])
        ),
    )
    about = _about("ticket")
    assert ticket_effects.close(None, about, {}, "rule-run:1") == "Closed."
    assert pressed == [("close", about.record_id, "Rule: rule")]
