"""A chosen template changes the command; no choice leaves plain text."""

from __future__ import annotations

from dotmac_connector_whatsapp.plugin import PLUGIN

_MESSAGE = {"address": "2348000000000", "text": "Your bill\nis ready"}


def test_plain_text_without_a_template() -> None:
    assert PLUGIN.message_command("whatsapp", _MESSAGE)["action"] == "send_text"


def test_a_template_takes_the_text_as_its_one_variable() -> None:
    command = PLUGIN.message_command(
        "whatsapp",
        {**_MESSAGE, "template": {"name": "notice", "language": "en", "params": 1}},
    )

    assert command["action"] == "send_template"
    assert command["params"]["variables"] == {"1": "Your bill is ready"}


def test_a_template_without_variables_takes_none() -> None:
    command = PLUGIN.message_command(
        "whatsapp",
        {**_MESSAGE, "template": {"name": "notice", "language": "en", "params": 0}},
    )

    assert "variables" not in command["params"]
